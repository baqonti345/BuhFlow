"""Хранилище: документы, журнал действий, пользователи, настройки."""
import hashlib
import hmac
import json
import secrets
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime

from . import config

_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id          INTEGER PRIMARY KEY,
    kind        TEXT NOT NULL DEFAULT 'unknown',
    status      TEXT NOT NULL DEFAULT 'new',
    source      TEXT NOT NULL DEFAULT 'upload',   -- upload / email / api / manual / chat
    sender      TEXT DEFAULT '',                  -- e-mail отправителя
    subject     TEXT DEFAULT '',
    message_id  TEXT DEFAULT '',                  -- Message-ID входящего письма
    file_name   TEXT DEFAULT '',
    file_path   TEXT DEFAULT '',
    mime        TEXT DEFAULT '',
    text        TEXT DEFAULT '',                  -- извлечённый текст
    extra_text  TEXT DEFAULT '',                  -- тело письма, ответы на уточнения
    data        TEXT DEFAULT '{}',                -- распознанные поля (JSON)
    issues      TEXT DEFAULT '[]',                -- замечания проверки (JSON)
    ai_raw      TEXT DEFAULT '',
    onec        TEXT DEFAULT '[]',                -- созданные в 1С объекты (JSON)
    error       TEXT DEFAULT '',
    created_by  TEXT DEFAULT '',
    approved_by TEXT DEFAULT '',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_doc_status ON documents(status);
CREATE TABLE IF NOT EXISTS events (
    id      INTEGER PRIMARY KEY,
    doc_id  INTEGER,
    ts      TEXT NOT NULL,
    who     TEXT DEFAULT '',
    action  TEXT NOT NULL,
    details TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_ev_doc ON events(doc_id);
CREATE TABLE IF NOT EXISTS mail_sent (
    message_id TEXT PRIMARY KEY,
    doc_id     INTEGER NOT NULL,
    ts         TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS users (
    username TEXT PRIMARY KEY,
    name     TEXT DEFAULT '',
    role     TEXT NOT NULL DEFAULT 'operator',   -- admin / operator / sales / lawyer
    pw_hash  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chat (               -- переписка с ИИ-помощником
    id      INTEGER PRIMARY KEY,
    ts      TEXT NOT NULL,
    who     TEXT DEFAULT '',
    role    TEXT NOT NULL,                        -- user / ai
    text    TEXT NOT NULL,
    doc_id  INTEGER
);
CREATE TABLE IF NOT EXISTS catalog (            -- справочники, загруженные из 1С
    kind  TEXT NOT NULL,                        -- party (контрагент) / item (номенклатура)
    key   TEXT NOT NULL,                        -- Ref_Key в 1С
    name  TEXT NOT NULL DEFAULT '',
    bin   TEXT DEFAULT '',
    data  TEXT DEFAULT '{}',                    -- остальные реквизиты (JSON): счета, полное имя, услуга
    PRIMARY KEY (kind, key)
);
CREATE TABLE IF NOT EXISTS batches (            -- пачки сканов
    id          INTEGER PRIMARY KEY,
    name        TEXT DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'new',    -- new / splitting / done / error
    files       TEXT DEFAULT '[]',              -- [{name, path}]
    pages_total INTEGER DEFAULT 0,
    pages_done  INTEGER DEFAULT 0,
    error       TEXT DEFAULT '',
    created_by  TEXT DEFAULT '',
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS registry (           -- ответы госреестров по БИН/ИИН
    bin  TEXT PRIMARY KEY,
    data TEXT NOT NULL,
    ts   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cat_bin ON catalog(kind, bin);
"""


NEW_COLUMNS = {
    "batch_id": "INTEGER",
    "ocr": "TEXT DEFAULT '{}'",      # что прочитал алгоритм (JSON)
    "light": "TEXT DEFAULT ''",      # green / yellow / red
    "checks": "TEXT DEFAULT '{}'",   # из чего сложился цвет: причины и сверка полей (JSON)
}


# admin — всё; operator — бухгалтерия; sales и lawyer — модуль договоров
ROLES = ("admin", "operator", "sales", "lawyer")


class UserError(Exception):
    """Ошибка, которую можно показать пользователю как есть."""


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


@contextmanager
def connect():
    with _lock:
        con = sqlite3.connect(config.DB_PATH)
        con.row_factory = sqlite3.Row
        try:
            yield con
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()


def init() -> str | None:
    """Создаёт таблицы и администратора. Возвращает сгенерированный пароль (если создан)."""
    with connect() as con:
        con.executescript(SCHEMA)
        have = {r["name"] for r in con.execute("PRAGMA table_info(documents)")}
        for col, ddl in NEW_COLUMNS.items():    # базы прошлых версий
            if col not in have:
                con.execute(f"ALTER TABLE documents ADD COLUMN {col} {ddl}")
        con.execute("CREATE INDEX IF NOT EXISTS idx_doc_batch ON documents(batch_id)")
    from . import ct_store, learn  # у договоров и обучения свои таблицы
    with connect() as con:
        con.executescript(learn.TABLE)
    ct_store.init()
    with connect() as con:
        if con.execute("SELECT COUNT(*) FROM users").fetchone()[0]:
            return None
    password = config.ADMIN_PASSWORD or secrets.token_urlsafe(8)
    add_user(config.ADMIN_USER, password, "admin", "Администратор")
    if not config.ADMIN_PASSWORD:
        (config.DATA_DIR / "ПАРОЛЬ.txt").write_text(
            f"Логин: {config.ADMIN_USER}\nПароль: {password}\n"
            "Смените пароль: Настройки → Пользователи. Потом удалите этот файл.\n", encoding="utf-8")
        return password
    return None


# ---------- настройки ----------

DEFAULT_SETTINGS = {
    "company": {"name": "", "bin": "", "iik": "", "bik": "", "bank": "", "kbe": "17",
                "address": "", "phone": "", "director": "", "accountant": "", "vat_payer": True},
    "ai": {"provider": "ollama", "url": "http://127.0.0.1:11434", "model": "qwen2.5:7b",
           "vision_model": "qwen2.5vl:7b", "api_key": "", "timeout": 300},
    "mail": {"enabled": False, "imap_host": "", "imap_port": 993, "imap_user": "", "imap_password": "",
             "imap_folder": "INBOX", "smtp_host": "", "smtp_port": 465, "smtp_user": "",
             "smtp_password": "", "from_name": "Бухгалтерия", "poll_minutes": 2,
             "auto_clarify": False, "allowed_senders": ""},
    "onec": {"enabled": False, "mode": "odata", "url": "", "user": "", "password": "", "organization_bin": "",
             "sync_minutes": 5},
    "rules": {"default_vat": 16, "knp_default": "710", "invoice_due_days": 5,
              "invoice_prefix": "", "invoice_next": 1, "auto_green": True},
    # Проверка БИН/ИИН: реестр юрлиц eGov (ключ data.egov.kz) и сервисы КГД (X-Portal-Token)
    "registry": {"egov_enabled": False, "egov_key": "", "kgd_enabled": False, "kgd_token": "",
                 "kgd_url": "https://portal.kgd.gov.kz", "cache_days": 14},
    # Разделы, которые пока выключены: код на месте, включаются в настройках
    "modules": {"contracts": False, "chat": False, "mail": False, "invoice_out": False},
    "api_token": "",
}


def get_setting(key: str):
    with connect() as con:
        row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    default = DEFAULT_SETTINGS.get(key)
    if not row:
        return json.loads(json.dumps(default))
    value = json.loads(row["value"])
    if isinstance(default, dict) and isinstance(value, dict):
        return {**default, **value}
    return value


def set_setting(key: str, value) -> None:
    with connect() as con:
        con.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value, ensure_ascii=False)))


def get_mapping() -> dict:
    with connect() as con:
        row = con.execute("SELECT value FROM settings WHERE key='mapping'").fetchone()
    if row:
        return json.loads(row["value"])
    return json.loads(config.DEFAULT_MAPPING.read_text(encoding="utf-8"))


def next_invoice_number() -> str:
    with _lock:
        rules = get_setting("rules")
        n = int(rules.get("invoice_next") or 1)
        rules["invoice_next"] = n + 1
        set_setting("rules", rules)
    return f"{rules.get('invoice_prefix') or ''}{n}"


# ---------- пользователи ----------

def _hash(password: str, salt: bytes) -> str:
    return salt.hex() + "$" + hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000).hex()


def add_user(username: str, password: str, role: str = "operator", name: str = "") -> None:
    username = username.strip().lower()
    if not username:
        raise UserError("Укажите логин")
    if len(password) < 6:
        raise UserError("Пароль должен быть не короче 6 символов")
    if role not in ROLES:
        raise UserError("Роль: " + ", ".join(ROLES))
    with connect() as con:
        con.execute(
            "INSERT INTO users(username,name,role,pw_hash) VALUES(?,?,?,?) "
            "ON CONFLICT(username) DO UPDATE SET name=excluded.name, role=excluded.role, pw_hash=excluded.pw_hash",
            (username, name, role, _hash(password, secrets.token_bytes(16))))


def check_user(username: str, password: str) -> dict | None:
    with connect() as con:
        row = con.execute("SELECT * FROM users WHERE username=?", (username.strip().lower(),)).fetchone()
    if not row:
        _hash(password, b"x" * 16)  # одинаковое время ответа
        return None
    salt = bytes.fromhex(row["pw_hash"].split("$")[0])
    if hmac.compare_digest(_hash(password, salt), row["pw_hash"]):
        return {"username": row["username"], "name": row["name"], "role": row["role"]}
    return None


def list_users() -> list[dict]:
    with connect() as con:
        return [dict(username=r["username"], name=r["name"], role=r["role"])
                for r in con.execute("SELECT * FROM users ORDER BY username")]


def delete_user(username: str) -> None:
    with connect() as con:
        admins = con.execute("SELECT COUNT(*) FROM users WHERE role='admin' AND username<>?",
                             (username,)).fetchone()[0]
        if not admins:
            raise UserError("Нельзя удалить последнего администратора")
        con.execute("DELETE FROM users WHERE username=?", (username,))


# ---------- документы ----------

JSON_FIELDS = ("data", "issues", "onec", "ocr", "checks")


def _row(row) -> dict:
    d = dict(row)
    for k in JSON_FIELDS:
        d[k] = json.loads(d[k] or ("[]" if k in ("issues", "onec") else "{}"))
    return d


def create_document(**fields) -> int:
    ts = now()
    fields.setdefault("created_at", ts)
    fields.setdefault("updated_at", ts)
    for k in JSON_FIELDS:
        if k in fields and not isinstance(fields[k], str):
            fields[k] = json.dumps(fields[k], ensure_ascii=False)
    cols = ",".join(fields)
    with connect() as con:
        cur = con.execute(f"INSERT INTO documents({cols}) VALUES ({','.join('?' * len(fields))})",
                          list(fields.values()))
        return cur.lastrowid


def update_document(doc_id: int, **fields) -> None:
    fields["updated_at"] = now()
    for k in JSON_FIELDS:
        if k in fields and not isinstance(fields[k], str):
            fields[k] = json.dumps(fields[k], ensure_ascii=False)
    sets = ",".join(f"{k}=?" for k in fields)
    with connect() as con:
        con.execute(f"UPDATE documents SET {sets} WHERE id=?", [*fields.values(), doc_id])


def get_document(doc_id: int) -> dict | None:
    with connect() as con:
        row = con.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone()
    return _row(row) if row else None


def list_documents(status: str = "", kind: str = "", q: str = "", limit: int = 300, light: str = "", batch_id: int = 0) -> list[dict]:
    sql, args = "SELECT * FROM documents WHERE 1=1", []
    if status:
        sql += f" AND status IN ({','.join('?' * len(status.split(',')))})"
        args += status.split(",")
    if kind:
        sql += " AND kind=?"
        args.append(kind)
    if light:
        sql += " AND light=?"
        args.append(light)
    if batch_id:
        sql += " AND batch_id=?"
        args.append(batch_id)
    if q:
        sql += " AND (data LIKE ? OR file_name LIKE ? OR sender LIKE ? OR subject LIKE ?)"
        args += [f"%{q}%"] * 4
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    with connect() as con:
        rows = con.execute(sql, args).fetchall()
    out = []
    for r in rows:
        d = _row(r)
        d.pop("text", None)
        d.pop("ai_raw", None)
        d.pop("ocr", None)
        out.append(d)
    return out


def counts() -> dict:
    with connect() as con:
        return {r["status"]: r["n"] for r in con.execute(
            "SELECT status, COUNT(*) n FROM documents GROUP BY status")}


def take_next(status: str) -> dict | None:
    """Берёт один документ в работу (атомарно)."""
    with connect() as con:
        row = con.execute("SELECT * FROM documents WHERE status=? ORDER BY id LIMIT 1",
                          (status,)).fetchone()
        if not row:
            return None
        con.execute("UPDATE documents SET status='processing', updated_at=? WHERE id=?",
                    (now(), row["id"]))
    return _row(row)


def requeue_interrupted() -> None:
    """После перезапуска: то, что обрабатывалось в момент остановки, возвращается в очередь."""
    with connect() as con:
        con.execute("UPDATE documents SET status='new' WHERE status='processing'")
        con.execute("UPDATE batches SET status='new', pages_done=0 WHERE status='splitting'")


# ---------- пачки ----------

def create_batch(name: str, files: list[dict], who: str, pages: int) -> int:
    with connect() as con:
        return con.execute("INSERT INTO batches(name,files,pages_total,created_by,created_at) VALUES(?,?,?,?,?)",
                           (name, json.dumps(files, ensure_ascii=False), pages, who, now())).lastrowid


def update_batch(batch_id: int, **f) -> None:
    with connect() as con:
        con.execute(f"UPDATE batches SET {','.join(k + '=?' for k in f)} WHERE id=?", [*f.values(), batch_id])


def take_batch() -> dict | None:
    with connect() as con:
        row = con.execute("SELECT * FROM batches WHERE status='new' ORDER BY id LIMIT 1").fetchone()
        if not row:
            return None
        con.execute("UPDATE batches SET status='splitting' WHERE id=?", (row["id"],))
    return {**dict(row), "files": json.loads(row["files"])}


def finish_batch(batch_id: int, docs: list[dict], who: str, **f) -> None:
    """Документы пачки и её готовность записываются вместе: либо всё, либо ничего."""
    ts = now()
    with connect() as con:
        for d in docs:
            con.execute("INSERT INTO documents(source,status,batch_id,file_name,file_path,ocr,error,light,"
                        "created_by,created_at,updated_at) VALUES('upload',?,?,?,?,?,?,?,?,?,?)",
                        (d.get("status", "new"), batch_id, d["file_name"], d["file_path"],
                         json.dumps(d["ocr"] or {}, ensure_ascii=False), d.get("error", ""), d.get("light", ""),
                         who, ts, ts))
        f["status"] = "done"
        con.execute(f"UPDATE batches SET {','.join(k + '=?' for k in f)} WHERE id=?", [*f.values(), batch_id])


def list_batches(limit: int = 20) -> list[dict]:
    with connect() as con:
        out = []
        for r in con.execute("SELECT * FROM batches ORDER BY id DESC LIMIT ?", (limit,)).fetchall():
            b = dict(r)
            b.pop("files")
            b["docs"] = b["waiting"] = b["in_1c"] = 0
            b["lights"] = {"green": 0, "yellow": 0, "red": 0}
            for x in con.execute("SELECT status, light, COUNT(*) n FROM documents WHERE batch_id=? "
                                 "GROUP BY status, light", (b["id"],)):
                b["docs"] += x["n"]
                if x["status"] in ("new", "processing"):
                    b["waiting"] += x["n"]
                elif x["light"] in b["lights"]:
                    b["lights"][x["light"]] += x["n"]
                if x["status"] in ("sent", "posted"):
                    b["in_1c"] += x["n"]
            out.append(b)
    return out


# ---------- ответы реестров ----------

def registry_get(bin_: str, days: float) -> dict | None:
    with connect() as con:
        row = con.execute("SELECT data, ts FROM registry WHERE bin=?", (bin_,)).fetchone()
    if not row or (datetime.now() - datetime.strptime(row["ts"], "%Y-%m-%d %H:%M:%S")).days >= days:
        return None
    return {**json.loads(row["data"]), "checked_at": row["ts"]}


def registry_put(bin_: str, data: dict) -> None:
    with connect() as con:
        con.execute("INSERT OR REPLACE INTO registry(bin,data,ts) VALUES(?,?,?)",
                    (bin_, json.dumps(data, ensure_ascii=False), now()))


def find_duplicates(doc_id: int, bin_: str, number: str, date: str, total: float) -> list[int]:
    if not (bin_ and number):
        return []
    with connect() as con:
        rows = con.execute(
            # дублем считается более поздний документ — сверяем только с ранними
            "SELECT id, data FROM documents WHERE (id<? OR ?=0) AND status NOT IN ('rejected')", (doc_id, doc_id)
        ).fetchall()
    out = []
    for r in rows:
        d = json.loads(r["data"] or "{}")
        sides = {(d.get("seller") or {}).get("bin"), (d.get("buyer") or {}).get("bin")}
        if (bin_ in sides and str(d.get("number", "")).strip() == number
                and d.get("date") == date and abs(float(d.get("total") or 0) - float(total or 0)) < 0.01):
            out.append(r["id"])
    return out


# ---------- журнал ----------

def log(doc_id: int | None, action: str, details: str = "", who: str = "система") -> None:
    with connect() as con:
        con.execute("INSERT INTO events(doc_id,ts,who,action,details) VALUES(?,?,?,?,?)",
                    (doc_id, now(), who, action, details[:4000]))


def events(doc_id: int | None = None, limit: int = 200) -> list[dict]:
    sql, args = "SELECT * FROM events", []
    if doc_id:
        sql += " WHERE doc_id=?"
        args.append(doc_id)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    with connect() as con:
        return [dict(r) for r in con.execute(sql, args)]


def remember_sent(message_id: str, doc_id: int) -> None:
    with connect() as con:
        con.execute("INSERT OR REPLACE INTO mail_sent(message_id,doc_id,ts) VALUES(?,?,?)",
                    (message_id, doc_id, now()))


def doc_by_sent(message_ids: list[str]) -> int | None:
    ids = [m for m in message_ids if m]
    if not ids:
        return None
    with connect() as con:
        row = con.execute(f"SELECT doc_id FROM mail_sent WHERE message_id IN ({','.join('?' * len(ids))})",
                          ids).fetchone()
    return row["doc_id"] if row else None


# ---------- справочники из 1С ----------

def replace_catalog(kind: str, rows: list[dict]) -> None:
    """Заменяет справочник целиком: rows — [{key, name, bin, ...остальные реквизиты}]."""
    with connect() as con:
        con.execute("DELETE FROM catalog WHERE kind=?", (kind,))
        con.executemany(
            "INSERT OR REPLACE INTO catalog(kind, key, name, bin, data) VALUES (?,?,?,?,?)",
            [(kind, r["key"], r.get("name") or "", r.get("bin") or "",
              json.dumps({k: v for k, v in r.items() if k not in ("key", "name", "bin")}, ensure_ascii=False))
             for r in rows])


def _cat_row(row) -> dict:
    return {"key": row["key"], "name": row["name"], "bin": row["bin"], **json.loads(row["data"] or "{}")}


def catalog_list(kind: str, q: str = "", limit: int = 50) -> list[dict]:
    # фильтр в Python: lower() в SQLite не понимает кириллицу
    with connect() as con:
        rows = [_cat_row(r) for r in con.execute("SELECT * FROM catalog WHERE kind=? ORDER BY name", (kind,)).fetchall()]
    if q:
        ql = q.lower()
        rows = [r for r in rows if ql in r["name"].lower() or q in r["bin"]]
    return rows[:limit]


def catalog_party(bin_: str) -> dict | None:
    if not bin_:
        return None
    with connect() as con:
        row = con.execute("SELECT * FROM catalog WHERE kind='party' AND bin=? LIMIT 1", (bin_,)).fetchone()
    return _cat_row(row) if row else None


def catalog_count(kind: str) -> int:
    with connect() as con:
        return con.execute("SELECT COUNT(*) FROM catalog WHERE kind=?", (kind,)).fetchone()[0]


# ---------- чат с ИИ-помощником ----------

def chat_add(role: str, text: str, who: str = "", doc_id: int | None = None) -> int:
    with connect() as con:
        cur = con.execute("INSERT INTO chat(ts,who,role,text,doc_id) VALUES(?,?,?,?,?)",
                          (now(), who, role, text[:8000], doc_id))
        return cur.lastrowid


def chat_history(limit: int = 60) -> list[dict]:
    with connect() as con:
        rows = con.execute("SELECT * FROM chat ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in reversed(rows)]


def chat_clear() -> None:
    with connect() as con:
        con.execute("DELETE FROM chat")


def docs_with_event(action: str) -> set[int]:
    with connect() as con:
        return {r[0] for r in con.execute("SELECT DISTINCT doc_id FROM events WHERE action=? AND doc_id IS NOT NULL",
                                          (action,))}
