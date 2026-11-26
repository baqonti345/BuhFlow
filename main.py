"""Запуск ИИ-бухгалтера.

    python main.py              — запуск и открытие в браузере
    python main.py --no-browser
"""
import sys
import threading
import time
import webbrowser

import uvicorn

from app import config, db


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if stream and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    new_password = db.init()
    url = f"http://127.0.0.1:{config.PORT}"
    print("=" * 60)
    print("  🧾 BuhFlow (ИИ-бухгалтер) запущен")
    print(f"  Открыть: {url}")
    print(f"  Логин: {config.ADMIN_USER}")
    if new_password:
        print(f"  Пароль: {new_password}   (сохранён в data/ПАРОЛЬ.txt)")
    if config.HOST not in ("127.0.0.1", "localhost"):
        print(f"  Доступ из сети: http://<IP этого компьютера>:{config.PORT}")
    print("  Остановить: закройте окно или Ctrl+C")
    print("=" * 60)
    if "--no-browser" not in sys.argv:
        threading.Thread(target=lambda: (time.sleep(1.5), webbrowser.open(url)), daemon=True).start()
    from app.web import app
    uvicorn.run(app, host=config.HOST, port=config.PORT, log_level="warning")


if __name__ == "__main__":
    main()
