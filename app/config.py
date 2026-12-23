"""Базовые настройки запуска (файл .env). Остальное настраивается в интерфейсе."""
import os
import secrets
import sys
from pathlib import Path


def base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def resource_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS"))
    return Path(__file__).resolve().parent.parent


def _load_env(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


# Имя ИИ-помощника в интерфейсе, журнале и подсказках. Меняется только здесь.
AI_NAME = "Oper AI"

BASE_DIR = base_dir()
_load_env(BASE_DIR / ".env")

DATA_DIR = Path(os.environ.get("BUH_DATA_DIR", BASE_DIR / "data"))
FILES_DIR = DATA_DIR / "files"
FILES_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "buh.db"

HOST = os.environ.get("BUH_HOST", "127.0.0.1")
PORT = int(os.environ.get("BUH_PORT", "8100"))
ADMIN_USER = os.environ.get("ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")

# Фоновая обработка (распознавание, почта, статусы 1С). 0 — выключить (для тестов)
WORKER = os.environ.get("BUH_WORKER", "1") == "1"

STATIC_DIR = resource_dir() / "app" / "static"
FONTS_DIR = STATIC_DIR / "fonts"
SKILLS_DIR = resource_dir() / "app" / "skills"
DEFAULT_MAPPING = resource_dir() / "app" / "mapping_default.json"


def secret_key() -> str:
    path = DATA_DIR / ".secret_key"
    if path.exists():
        return path.read_text().strip()
    key = secrets.token_urlsafe(48)
    path.write_text(key)
    return key
