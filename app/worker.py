"""Фоновая работа: распознавание очереди, приём почты, отправка в 1С, статусы проведения."""
import threading
import time
import traceback

from . import db, mail, onec, pipeline

_stop = threading.Event()
_last = {"mail": 0.0, "sync": 0.0}
state = {"running": False, "last_error": "", "last_mail": "", "last_sync": ""}


_send_lock = threading.Lock()


def send_to_1c(doc: dict, who: str = "система") -> dict:
    """Отправляет одобренный документ в 1С. Возвращает обновлённый документ.

    Кнопка «Одобрить» и фоновая отправка могут сработать одновременно — по одному
    документу за раз и с перечиткой статуса, чтобы в 1С не появилось двух копий."""
    with _send_lock:
        doc = db.get_document(doc["id"])
        if doc["status"] not in ("approved", "error"):
            return doc
        return _send(doc, who)


def _send(doc: dict, who: str) -> dict:
    try:
        created = onec.send(doc)
        main = next((c for c in created if c.get("ref")), {})
        db.update_document(doc["id"], status="sent", onec=created, error="")
        db.log(doc["id"], "Создан в 1С", f"{main.get('title', '')} № {main.get('number', '')} (не проведён)", who)
    except Exception as e:
        db.update_document(doc["id"], status="error", error=f"1С: {e}"[:1000])
        db.log(doc["id"], "Ошибка отправки в 1С", str(e), who)
    return db.get_document(doc["id"])


def tick() -> None:
    # 1. распознавание
    for _ in range(5):
        doc = db.take_next("new")
        if not doc:
            break
        pipeline.process(doc)

    # 2. почта
    mcfg = db.get_setting("mail")
    if mcfg.get("enabled") and time.time() - _last["mail"] > 60 * float(mcfg.get("poll_minutes") or 2):
        _last["mail"] = time.time()
        try:
            n = mail.poll()
            state["last_mail"] = f"{db.now()}: писем {n}"
        except Exception as e:
            state["last_mail"] = f"{db.now()}: {e}"

    # 3. одобренные → 1С
    ocfg = db.get_setting("onec")
    if ocfg.get("enabled"):
        for d in db.list_documents(status="approved", limit=10):
            send_to_1c(db.get_document(d["id"]))
        # 4. проверка проведения
        if time.time() - _last["sync"] > 60 * float(ocfg.get("sync_minutes") or 5):
            _last["sync"] = time.time()
            try:
                client = onec.Client()
                for d in db.list_documents(status="sent", limit=200):
                    full = db.get_document(d["id"])
                    if onec.sync_status(full, client):
                        db.update_document(d["id"], status="posted")
                        db.log(d["id"], "Проведён в 1С", "Бухгалтер провёл документ")
                state["last_sync"] = db.now()
            except Exception as e:
                state["last_sync"] = f"{db.now()}: {e}"


def _loop() -> None:
    state["running"] = True
    while not _stop.is_set():
        try:
            tick()
            state["last_error"] = ""
        except Exception as e:
            state["last_error"] = f"{db.now()}: {e}"
            traceback.print_exc()
        _stop.wait(3)
    state["running"] = False


def start() -> None:
    threading.Thread(target=_loop, daemon=True, name="buh-worker").start()


def stop() -> None:
    _stop.set()
