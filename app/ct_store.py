"""Модуль договоров: хранилище (справочники, договоры, версии, правки, комментарии, ссылки клиентов)."""
import json
import secrets
from datetime import datetime, timedelta

from . import db

SCHEMA = """
CREATE TABLE IF NOT EXISTS ct_parties (          -- клиенты (импорт из Битрикс24 или вручную)
    id INTEGER PRIMARY KEY, bin TEXT UNIQUE, name TEXT NOT NULL, address TEXT DEFAULT '',
    bank TEXT DEFAULT '', bik TEXT DEFAULT '', iik TEXT DEFAULT '', contact TEXT DEFAULT '',
    phone TEXT DEFAULT '', email TEXT DEFAULT '', signer TEXT DEFAULT '', basis TEXT DEFAULT '',
    source TEXT DEFAULT 'manual', created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ct_companies (        -- компании группы (поставщики)
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, bin TEXT DEFAULT '', address TEXT DEFAULT '',
    bank TEXT DEFAULT '', bik TEXT DEFAULT '', iik TEXT DEFAULT '', signer TEXT DEFAULT '',
    basis TEXT DEFAULT 'Устава', phone TEXT DEFAULT '', email TEXT DEFAULT '', city TEXT DEFAULT 'г. Алматы',
    number_prefix TEXT DEFAULT '', number_next INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS ct_services (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, description TEXT DEFAULT '', unit TEXT DEFAULT 'усл.',
    price REAL DEFAULT 0, vat_rate INTEGER, company_ids TEXT DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS ct_templates (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, company_id INTEGER, service_ids TEXT DEFAULT '[]',
    version INTEGER DEFAULT 1, file_path TEXT NOT NULL, file_name TEXT DEFAULT '',
    placeholders TEXT DEFAULT '[]', active INTEGER DEFAULT 1, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ct_clauses (          -- библиотека пунктов: согласованные варианты
    id INTEGER PRIMARY KEY, code TEXT UNIQUE NOT NULL, title TEXT NOT NULL, category TEXT DEFAULT '',
    variants TEXT DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS ct_contracts (
    id INTEGER PRIMARY KEY, number TEXT DEFAULT '', date TEXT DEFAULT '', status TEXT NOT NULL DEFAULT 'draft',
    company_id INTEGER, party_id INTEGER, template_id INTEGER, template_version INTEGER,
    fields TEXT DEFAULT '{}', items TEXT DEFAULT '[]', clauses TEXT DEFAULT '{}',
    blocks TEXT DEFAULT '[]', version INTEGER DEFAULT 1, meta TEXT DEFAULT '{}',
    base_path TEXT DEFAULT '', signed_path TEXT DEFAULT '', word_version INTEGER,
    created_by TEXT DEFAULT '', created_by_login TEXT DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ct_versions (
    id INTEGER PRIMARY KEY, contract_id INTEGER NOT NULL, n INTEGER NOT NULL, blocks TEXT NOT NULL,
    ts TEXT NOT NULL, who TEXT DEFAULT '', note TEXT DEFAULT '', UNIQUE(contract_id, n)
);
CREATE TABLE IF NOT EXISTS ct_changes (          -- корректировки «было → стало»
    id INTEGER PRIMARY KEY, contract_id INTEGER NOT NULL, kind TEXT NOT NULL,      -- edit / insert / delete
    block_id TEXT, after_block TEXT, old_text TEXT DEFAULT '', new_text TEXT DEFAULT '',
    source TEXT NOT NULL, author TEXT DEFAULT '', status TEXT NOT NULL DEFAULT 'pending',
    base_version INTEGER, conflict INTEGER DEFAULT 0, risks TEXT DEFAULT '[]', fields TEXT DEFAULT '[]',
    decision TEXT DEFAULT '', decided_by TEXT DEFAULT '', applied_version INTEGER,
    ts TEXT NOT NULL, decided_at TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_ctch ON ct_changes(contract_id, status);
CREATE TABLE IF NOT EXISTS ct_comments (
    id INTEGER PRIMARY KEY, contract_id INTEGER NOT NULL, block_id TEXT, change_id INTEGER,
    author TEXT DEFAULT '', role TEXT DEFAULT '', text TEXT NOT NULL, internal INTEGER DEFAULT 0, ts TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ct_links (
    token TEXT PRIMARY KEY, contract_id INTEGER NOT NULL, client_name TEXT DEFAULT '', email TEXT DEFAULT '',
    expires_at TEXT NOT NULL, revoked INTEGER DEFAULT 0, created_by TEXT DEFAULT '', created_at TEXT NOT NULL,
    last_seen TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS ct_events (
    id INTEGER PRIMARY KEY, contract_id INTEGER, ts TEXT NOT NULL, who TEXT DEFAULT '',
    action TEXT NOT NULL, details TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_ctev ON ct_events(contract_id);
CREATE TABLE IF NOT EXISTS ct_imports (
    id INTEGER PRIMARY KEY, ts TEXT NOT NULL, who TEXT DEFAULT '', file_name TEXT DEFAULT '',
    added INTEGER DEFAULT 0, updated INTEGER DEFAULT 0, errors INTEGER DEFAULT 0
);
"""

STATUSES = {
    "draft": "Черновик", "client": "У клиента", "client_word": "У клиента (Word)",
    "review": "На проверке у юриста", "agreed": "Согласован", "signing": "На подписании",
    "signed": "Подписан", "cancelled": "Отменён",
}
CHANGE_STATUSES = {"pending": "Ждёт решения", "accepted": "Принята", "rejected": "Отклонена",
                   "countered": "Своя формулировка юриста", "superseded": "Заменена новой"}

JSON = {"fields", "items", "clauses", "blocks", "meta", "service_ids", "placeholders", "variants",
        "company_ids", "risks"}
JSON_FIELDS_BY_TABLE = {
    "ct_contracts": ("fields", "items", "clauses", "blocks", "meta"),
    "ct_templates": ("service_ids", "placeholders"),
    "ct_clauses": ("variants",),
    "ct_services": ("company_ids",),
    "ct_changes": ("risks", "fields"),
    "ct_versions": ("blocks",),
}


def init() -> None:
    with db.connect() as con:
        con.executescript(SCHEMA)


def _dump(table: str, fields: dict) -> dict:
    out = dict(fields)
    for k in JSON_FIELDS_BY_TABLE.get(table, ()):
        if k in out and not isinstance(out[k], str):
            out[k] = json.dumps(out[k], ensure_ascii=False)
    return out


def _load(table: str, row) -> dict | None:
    if row is None:
        return None
    d = dict(row)
    for k in JSON_FIELDS_BY_TABLE.get(table, ()):
        if k in d:
            d[k] = json.loads(d[k] or ("{}" if k in ("fields", "clauses", "meta") else "[]"))
    return d


def insert(table: str, **fields) -> int:
    fields = _dump(table, fields)
    cols = ",".join(fields)
    with db.connect() as con:
        return con.execute(f"INSERT INTO {table}({cols}) VALUES ({','.join('?' * len(fields))})",
                           list(fields.values())).lastrowid


def update(table: str, row_id, key: str = "id", **fields) -> None:
    if table in ("ct_contracts", "ct_parties"):
        fields["updated_at"] = db.now()
    fields = _dump(table, fields)
    sets = ",".join(f"{k}=?" for k in fields)
    with db.connect() as con:
        con.execute(f"UPDATE {table} SET {sets} WHERE {key}=?", [*fields.values(), row_id])


def get(table: str, row_id, key: str = "id") -> dict | None:
    with db.connect() as con:
        return _load(table, con.execute(f"SELECT * FROM {table} WHERE {key}=?", (row_id,)).fetchone())


def select(table: str, where: str = "1=1", args=(), order: str = "id") -> list[dict]:
    with db.connect() as con:
        return [_load(table, r) for r in con.execute(f"SELECT * FROM {table} WHERE {where} ORDER BY {order}", args)]


def delete(table: str, row_id) -> None:
    with db.connect() as con:
        con.execute(f"DELETE FROM {table} WHERE id=?", (row_id,))


# ---------- журнал ----------

def log(contract_id: int | None, action: str, details: str = "", who: str = "система") -> None:
    insert("ct_events", contract_id=contract_id, ts=db.now(), who=who, action=action, details=details[:4000])


def events(contract_id: int) -> list[dict]:
    return select("ct_events", "contract_id=?", (contract_id,), "id DESC")


# ---------- номер договора ----------

def next_number(company_id: int, date: str) -> str:
    with db._lock:
        c = get("ct_companies", company_id)
        n = int(c.get("number_next") or 1)
        update("ct_companies", company_id, number_next=n + 1)
    prefix = (c.get("number_prefix") or "").replace("{ГГГГ}", date[:4]).replace("{ГГ}", date[2:4])
    return f"{prefix}{n}"


# ---------- ссылки для клиента ----------

def create_link(contract_id: int, client_name: str, email: str, days: int, who: str) -> dict:
    token = secrets.token_urlsafe(24)
    expires = (datetime.now() + timedelta(days=max(1, min(days, 90)))).strftime("%Y-%m-%d %H:%M:%S")
    with db.connect() as con:
        con.execute("INSERT INTO ct_links(token,contract_id,client_name,email,expires_at,created_by,created_at) "
                    "VALUES(?,?,?,?,?,?,?)", (token, contract_id, client_name, email, expires, who, db.now()))
    return get("ct_links", token, "token")


def links(contract_id: int) -> list[dict]:
    return select("ct_links", "contract_id=?", (contract_id,), "created_at DESC")


def link_by_token(token: str) -> dict | None:
    link = get("ct_links", token, "token")
    if not link or link["revoked"] or link["expires_at"] < db.now():
        return None
    return link
