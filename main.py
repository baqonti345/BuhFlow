"""Запуск ИИ-бухгалтера.

    python main.py                — всё сразу: сервер, Ollama, 1С с обработкой-мостом, браузер
    python main.py --no-browser   — то же, без открытия браузера
    python main.py --server-only  — только сервер BuhFlow (Ollama и 1С не трогать)
"""
import sys

import uvicorn

from app import config, db, launcher


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if stream and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    new_password = db.init()
    server_only = "--server-only" in sys.argv
    if not server_only:
        launcher.prepare()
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
    open_browser = "--no-browser" not in sys.argv
    if server_only:
        if open_browser:
            import threading, time, webbrowser
            threading.Thread(target=lambda: (time.sleep(1.5), webbrowser.open(url)), daemon=True).start()
    else:
        launcher.start(url, open_browser)
    from app.web import app
    try:
        uvicorn.run(app, host=config.HOST, port=config.PORT, log_level="warning")
    finally:
        launcher.shutdown()


if __name__ == "__main__":
    main()
