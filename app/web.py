"""Веб-интерфейс и API ИИ-бухгалтера."""
import asyncio
import json
import re
import time
from contextlib import asynccontextmanager
from datetime import datetime
from io import BytesIO
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.middleware.sessions import SessionMiddleware

from . import assistant, bridge, hr, config, db, extract, invoice_pdf, llm, mail, onec, pipeline, validate, worker
from .schema import INCOMING, KINDS, STATUSES, WITH_DUE, WITH_TURNOVER, normalize

SECRET_FIELDS = {("mail", "imap_password"), ("mail", "smtp_password"), ("onec", "password"), ("ai", "api_key")}
MASK = "••••••"


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init()
    if config.WORKER:
        worker.start()
    yield
    worker.stop()


app = FastAPI(title="ИИ-бухгалтер", lifespan=lifespan, docs_url=None, redoc_url=None)
app.add_middleware(SessionMiddleware, secret_key=config.secret_key(), session_cookie="buh_session",
                   max_age=60 * 60 * 12, same_site="lax")
app.mount("/static", StaticFiles(directory=config.STATIC_DIR), name="static")


@app.exception_handler(db.UserError)
@app.exception_handler(onec.OneCError)
@app.exception_handler(mail.MailError)
@app.exception_handler(llm.AIError)
async def user_error(_: Request, exc: Exception):
    return JSONResponse({"detail": str(exc)}, status_code=400)


# ---------- доступ ----------

def user(request: Request) -> dict:
    u = request.session.get("user")
    if not u:
        raise HTTPException(401, "Нужно войти")
    return u


def admin(u: dict = Depends(user)) -> dict:
    if u["role"] != "admin":
        raise HTTPException(403, "Только для администратора")
    return u


def who(u: dict) -> str:
    return u.get("name") or u["username"]


_fails: dict[str, list[float]] = {}


class LoginIn(BaseModel):
    username: str
    password: str


@app.post("/api/login")
async def login(data: LoginIn, request: Request):
    ip = request.client.host if request.client else "?"
    recent = [t for t in _fails.get(ip, []) if time.time() - t < 600]
    if len(recent) >= 10:
        raise HTTPException(429, "Слишком много попыток. Подождите 10 минут")
    u = db.check_user(data.username, data.password)
    if not u:
        _fails[ip] = recent + [time.time()]
        await asyncio.sleep(1)
        raise HTTPException(401, "Неверный логин или пароль")
    request.session["user"] = u
    db.log(None, "Вход в систему", "", u["username"])
    return u


@app.post("/api/logout")
def logout(request: Request):
    request.session.clear()
    return {"ok": True}


@app.get("/api/me")
def me(u: dict = Depends(user)):
    return {**u, "kinds": KINDS, "incoming": INCOMING, "with_turnover": WITH_TURNOVER, "with_due": WITH_DUE, "statuses": STATUSES, "worker": worker.state,
            "onec_enabled": db.get_setting("onec").get("enabled"),
            "company_set": bool(db.get_setting("company").get("bin"))}


# ---------- документы ----------

@app.get("/api/documents")
def documents(status: str = "", kind: str = "", q: str = "", _: dict = Depends(user)):
    return db.list_documents(status=status, kind=kind, q=q)


@app.get("/api/counts")
def counts(_: dict = Depends(user)):
    c = db.counts()
    c["todo"] = sum(1 for i in assistant.todo_items() if i["group"] == "do")
    return c


def _save_upload(f: UploadFile, content: bytes) -> Path:
    if Path(f.filename or "").suffix.lower() not in extract.SUPPORTED:
        raise db.UserError(f"Формат файла «{f.filename}» не поддерживается. Подходят: PDF, фото, Excel, Word")
    if len(content) > 25 * 1024 * 1024:
        raise db.UserError(f"Файл «{f.filename}» больше 25 МБ")
    return mail.save_file(content, f.filename or "file")


@app.post("/api/documents/upload")
async def upload(files: list[UploadFile] = File(...), u: dict = Depends(user)):
    ids = []
    for f in files:
        content = await f.read()
        path = _save_upload(f, content)
        doc_id = db.create_document(source="upload", file_name=f.filename, file_path=str(path),
                                    mime=f.content_type or "", created_by=who(u))
        db.log(doc_id, "Загружен файл", f.filename or "", who(u))
        ids.append(doc_id)
    return {"ids": ids}


class DocIn(BaseModel):
    kind: str | None = None
    data: dict


def _prepare(kind: str, raw: dict, old: dict | None = None) -> dict:
    data = normalize(raw)
    data["_edited"] = True
    if old and old.get("_kind_locked"):
        data["_kind_locked"] = True
    if kind in KINDS and kind != "unknown":
        data = pipeline.fill_our_side(kind, data)
    return data


@app.post("/api/documents/manual")
def manual(body: DocIn, u: dict = Depends(user)):
    kind = body.kind if body.kind in KINDS else "unknown"
    if kind == "invoice_out" and not body.data.get("number"):
        body.data["number"] = db.next_invoice_number()
    data = _prepare(kind, body.data)
    data["_kind_locked"] = True
    doc_id = db.create_document(source="manual", kind=kind, status="review", data=data, created_by=who(u))
    pipeline.evaluate(doc_id, kind, data)
    db.log(doc_id, "Создан вручную", KINDS[kind], who(u))
    return _full(doc_id)


def _full(doc_id: int) -> dict:
    doc = db.get_document(doc_id)
    if not doc:
        raise HTTPException(404, "Документ не найден")
    doc.pop("ai_raw", None)
    doc["missing"] = validate.missing_fields(doc["kind"], doc["data"]) if doc["data"] else []
    doc["events"] = db.events(doc_id, 100)
    doc["has_file"] = bool(doc.get("file_path")) and Path(doc["file_path"]).exists()
    return doc


@app.get("/api/documents/{doc_id}")
def document(doc_id: int, _: dict = Depends(user)):
    return _full(doc_id)


@app.get("/api/documents/{doc_id}/file")
def document_file(doc_id: int, _: dict = Depends(user)):
    doc = db.get_document(doc_id)
    if not doc or not doc.get("file_path") or not Path(doc["file_path"]).exists():
        raise HTTPException(404, "Файла нет")
    return FileResponse(doc["file_path"], filename=doc["file_name"], content_disposition_type="inline")


LOCKED = ("sent", "posted")


@app.put("/api/documents/{doc_id}")
def save(doc_id: int, body: DocIn, u: dict = Depends(user)):
    doc = db.get_document(doc_id)
    if not doc:
        raise HTTPException(404, "Документ не найден")
    if doc["status"] in LOCKED:
        raise db.UserError("Документ уже создан в 1С — правьте его в 1С")
    kind = body.kind if body.kind in KINDS else doc["kind"]
    data = _prepare(kind, body.data, doc["data"])
    if kind != doc["kind"]:
        data["_kind_locked"] = True
    if kind == "invoice_out":
        pipeline.recalc(data)
    status = "review" if doc["status"] in ("error", "clarify", "new", "approved", "rejected") else doc["status"]
    db.update_document(doc_id, status=status, error="")
    pipeline.evaluate(doc_id, kind, data)
    db.log(doc_id, "Изменён", "Правка полей", who(u))
    return _full(doc_id)


@app.post("/api/documents/{doc_id}/reprocess")
def reprocess(doc_id: int, u: dict = Depends(user)):
    doc = db.get_document(doc_id)
    if doc["status"] in LOCKED:
        raise db.UserError("Документ уже в 1С")
    data = doc["data"] or {}
    data.pop("_edited", None)
    db.update_document(doc_id, status="new", data=data, error="")
    db.log(doc_id, "Отправлен на повторное распознавание", "", who(u))
    return _full(doc_id)


@app.post("/api/documents/{doc_id}/approve")
def approve(doc_id: int, u: dict = Depends(user)):
    doc = db.get_document(doc_id)
    if doc["status"] in LOCKED:
        raise db.UserError("Документ уже в 1С")
    issues = validate.check(doc_id, doc["kind"], doc["data"])
    db.update_document(doc_id, issues=issues)
    if validate.has_errors(issues):
        raise db.UserError("Сначала исправьте ошибки (отмечены красным)")
    db.update_document(doc_id, status="approved", approved_by=who(u))
    db.log(doc_id, "Одобрен", "", who(u))
    if db.get_setting("onec").get("enabled"):
        worker.send_to_1c(db.get_document(doc_id), who(u))
    return _full(doc_id)


@app.post("/api/documents/{doc_id}/send1c")
def send1c(doc_id: int, u: dict = Depends(user)):
    doc = db.get_document(doc_id)
    if doc["status"] not in ("approved", "error"):
        raise db.UserError("Отправить можно одобренный документ")
    if not doc["data"] or validate.has_errors(validate.check(doc_id, doc["kind"], doc["data"])):
        raise db.UserError("В документе есть ошибки — исправьте и одобрите заново")
    worker.send_to_1c(doc, who(u))
    return _full(doc_id)


@app.post("/api/documents/{doc_id}/sync")
def sync(doc_id: int, u: dict = Depends(user)):
    doc = db.get_document(doc_id)
    if onec.sync_status(doc):
        db.update_document(doc_id, status="posted")
        db.log(doc_id, "Проведён в 1С", "", who(u))
    return _full(doc_id)


class RejectIn(BaseModel):
    reason: str = ""


@app.post("/api/documents/{doc_id}/reject")
def reject(doc_id: int, body: RejectIn, u: dict = Depends(user)):
    doc = db.get_document(doc_id)
    if doc["status"] in LOCKED:
        raise db.UserError("Документ уже в 1С — пометьте его на удаление в 1С")
    db.update_document(doc_id, status="rejected")
    db.log(doc_id, "Отклонён", body.reason, who(u))
    return _full(doc_id)


@app.get("/api/documents/{doc_id}/clarify")
def clarify_draft(doc_id: int, _: dict = Depends(user)):
    doc = db.get_document(doc_id)
    return mail.draft_clarification(doc, validate.missing_fields(doc["kind"], doc["data"] or {}))


class MailIn(BaseModel):
    to: str
    subject: str
    body: str


@app.post("/api/documents/{doc_id}/clarify")
def clarify_send(doc_id: int, body: MailIn, u: dict = Depends(user)):
    mail.send_clarification(doc_id, [], body.model_dump(), who(u))
    db.update_document(doc_id, status="clarify")
    return _full(doc_id)


# ---------- счета клиентам ----------

@app.get("/api/documents/{doc_id}/invoice.pdf")
def invoice(doc_id: int, _: dict = Depends(user)):
    doc = db.get_document(doc_id)
    if doc["kind"] != "invoice_out":
        raise db.UserError("PDF формируется только для счетов клиентам")
    pdf = invoice_pdf.build(doc["data"], db.get_setting("company"))
    name = f"Счет_{doc['data'].get('number', doc_id)}.pdf"
    from urllib.parse import quote
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f"inline; filename*=UTF-8''{quote(name)}"})


@app.post("/api/documents/{doc_id}/email-invoice")
def email_invoice(doc_id: int, body: MailIn, u: dict = Depends(user)):
    doc = db.get_document(doc_id)
    if doc["kind"] != "invoice_out":
        raise db.UserError("Отправить можно только счёт клиенту")
    pdf = invoice_pdf.build(doc["data"], db.get_setting("company"))
    mail.send(body.to, body.subject, body.body, doc_id=doc_id,
              attachments=[(f"Счет_{doc['data'].get('number', doc_id)}.pdf", pdf, "application/pdf")])
    db.log(doc_id, "Счёт отправлен клиенту", f"Кому: {body.to}", who(u))
    return _full(doc_id)


@app.get("/api/parties")
def parties(q: str = "", _: dict = Depends(user)):
    """Контрагенты для автозаполнения: сначала справочник 1С, затем встречавшиеся в документах."""
    found: dict[str, dict] = {}
    for p in db.catalog_list("party", q, 30):
        if p.get("bin"):
            found[p["bin"]] = {"name": p["name"], "bin": p["bin"], "iik": p.get("iik", ""), "bik": p.get("bik", ""),
                               "bank": p.get("bank", ""), "source": "1С"}
    our = db.get_setting("company").get("bin")
    for d in db.list_documents(limit=2000):
        for side in ("buyer", "seller"):
            p = (d.get("data") or {}).get(side) or {}
            if p.get("bin") and p["bin"] != our and (p["bin"] not in found or found[p["bin"]].get("source") != "1С"):
                if not q or q.lower() in (p.get("name", "") + p["bin"]).lower():
                    cur = found.setdefault(p["bin"], {})
                    for k, v in p.items():  # собираем самые полные реквизиты
                        if v and not cur.get(k):
                            cur[k] = v
    return list(found.values())[:30]


@app.get("/api/items")
def items(q: str = "", _: dict = Depends(user)):
    """Номенклатура из 1С для подсказок в строках документа."""
    return [{"name": i["name"], "service": i.get("service")} for i in db.catalog_list("item", q, 30)]


@app.get("/api/catalogs")
def catalogs_status(_: dict = Depends(user)):
    info = db.get_setting("catalog_sync") or {}
    return {**info, "parties_now": db.catalog_count("party"), "items_now": db.catalog_count("item")}


@app.post("/api/catalogs/sync")
def catalogs_sync(u: dict = Depends(user)):
    r = onec.sync_catalogs()
    db.log(None, "Справочники из 1С", r["message"], who(u))
    return r


# ---------- выгрузка в Excel (если прямого подключения к 1С нет) ----------

class ChatIn(BaseModel):
    text: str


@app.get("/api/chat")
def chat_history(_: dict = Depends(user)):
    return db.chat_history()


@app.post("/api/chat")
def chat(body: ChatIn, u: dict = Depends(user)):
    return assistant.answer(body.text, who(u))


@app.delete("/api/chat")
def chat_clear(_: dict = Depends(user)):
    db.chat_clear()
    return {"ok": True}


@app.get("/api/todo")
def todo(_: dict = Depends(user)):
    return assistant.todo_items()


# ---------- кадры: сотрудники, шаблоны, выпуск документов ----------

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


class EmployeeIn(BaseModel):
    fio: str
    fio_rp: str = ""
    fio_dp: str = ""
    iin: str = ""
    position: str = ""
    department: str = ""
    salary: float | str = 0
    hire_date: str = ""
    fire_date: str = ""
    phone: str = ""
    address: str = ""
    extra: dict = {}
    active: bool = True


class GenerateIn(BaseModel):
    template_id: int
    employee_ids: list[int]
    extra: dict = {}


def _download(path: str, name: str) -> FileResponse:
    return FileResponse(path, filename=name, media_type=DOCX if name.endswith(".docx") else "application/zip")


@app.get("/api/hr/kinds")
def hr_kinds(_: dict = Depends(user)):
    return {"kinds": hr.KINDS, "auto": [hr.key(f) for f in hr.AUTO_FIELDS], "auto_names": hr.AUTO_FIELDS}


@app.get("/api/hr/employees")
def hr_employees(q: str = "", department: str = "", all: bool = False, _: dict = Depends(user)):
    return hr.employees(q, department, active_only=not all)


@app.post("/api/hr/employees")
def hr_employee_add(body: EmployeeIn, u: dict = Depends(user)):
    emp_id = hr.save_employee(body.model_dump())
    db.log(None, "Сотрудник добавлен", body.fio, who(u))
    return hr.employee(emp_id)


@app.put("/api/hr/employees/{emp_id}")
def hr_employee_save(emp_id: int, body: EmployeeIn, u: dict = Depends(user)):
    hr.employee(emp_id)
    hr.save_employee(body.model_dump(), emp_id)
    db.log(None, "Сотрудник изменён", body.fio, who(u))
    return hr.employee(emp_id)


@app.delete("/api/hr/employees/{emp_id}")
def hr_employee_delete(emp_id: int, u: dict = Depends(user)):
    e = hr.employee(emp_id)
    hr.delete_employee(emp_id)
    db.log(None, "Сотрудник удалён", e["fio"], who(u))
    return {"ok": True}


@app.post("/api/hr/employees/import")
async def hr_employees_import(file: UploadFile = File(...), u: dict = Depends(user)):
    res = hr.import_employees(file.filename or "", await file.read())
    db.log(None, "Загрузка сотрудников", f"новых {res['added']}, обновлено {res['updated']}", who(u))
    return res


@app.get("/api/hr/templates")
def hr_templates(_: dict = Depends(user)):
    return hr.templates()


@app.post("/api/hr/templates")
async def hr_template_add(file: UploadFile = File(...), name: str = Form(""), kind: str = Form("other"),
                          u: dict = Depends(user)):
    tpl_id = hr.save_template(name, kind, file.filename or "", await file.read())
    t = hr.template(tpl_id)
    db.log(None, "Шаблон загружен", f"{t['name']} ({t['kind_name']}), полей: {len(t['fields'])}", who(u))
    return t


@app.post("/api/hr/templates/samples")
def hr_template_samples(u: dict = Depends(user)):
    n = hr.add_samples()
    if n:
        db.log(None, "Образцы шаблонов", f"добавлено: {n}", who(u))
    return {"added": n}


@app.get("/api/hr/templates/{tpl_id}/file")
def hr_template_file(tpl_id: int, _: dict = Depends(user)):
    t = hr.template(tpl_id)
    return _download(t["file_path"], t["file_name"] or f"{t['name']}.docx")


@app.delete("/api/hr/templates/{tpl_id}")
def hr_template_delete(tpl_id: int, u: dict = Depends(user)):
    t = hr.template(tpl_id)
    hr.delete_template(tpl_id)
    db.log(None, "Шаблон удалён", t["name"], who(u))
    return {"ok": True}


@app.post("/api/hr/generate")
def hr_generate(body: GenerateIn, u: dict = Depends(user)):
    res = hr.generate(body.template_id, body.employee_ids, body.extra, who(u))
    return {"docs": res["docs"], "missing": res["missing"], "file_name": res["file_name"],
            "download": f"/api/hr/download?path={Path(res['file']).name}"}


@app.get("/api/hr/download")
def hr_download(path: str, name: str = "", _: dict = Depends(user)):
    p = hr.hr_dir() / Path(path).name  # только файлы из папки кадров
    if not p.exists() or not p.name.startswith(("doc_", "pack_", "edit_")):
        raise HTTPException(404, "Файл не найден")
    if p.name.startswith("edit_"):
        safe = re.sub(r'[\\/:*?"<>|]+', " ", Path(name).name).strip() or "Документ.docx"
        return _download(str(p), safe if safe.lower().endswith(".docx") else safe + ".docx")
    for d in hr.journal(1000):
        if Path(d["file_path"]).name == p.name:
            return _download(*hr.doc_file(d["id"]))
    return _download(str(p), "Кадровые документы.zip")


@app.get("/api/hr/journal")
def hr_journal(_: dict = Depends(user)):
    return hr.journal()


@app.get("/api/hr/docs/{doc_id}/file")
def hr_doc_file(doc_id: int, _: dict = Depends(user)):
    return _download(*hr.doc_file(doc_id))


@app.post("/api/hr/docs/{doc_id}/esutd")
def hr_doc_esutd(doc_id: int, u: dict = Depends(user)):
    hr.mark_esutd(doc_id, who(u))
    return {"ok": True}


@app.post("/api/hr/doc-text")
async def hr_doc_text(file: UploadFile = File(...), _: dict = Depends(user)):
    """Текст загруженного документа, чтобы показать его рядом с полем запроса."""
    if not (file.filename or "").lower().endswith(".docx"):
        raise db.UserError("Нужен файл Word .docx")
    return {"text": hr.document_text(await file.read())}


@app.post("/api/hr/ai-edit")
async def hr_ai_edit(file: UploadFile = File(...), request: str = Form(...), u: dict = Depends(user)):
    """Документ + запрос свободным текстом → исправленный .docx."""
    res = hr.ai_edit(file.filename or "документ.docx", await file.read(), request, who(u))
    from urllib.parse import quote
    res["download"] = f"/api/hr/download?path={res['file']}&name={quote(res['name'])}"
    return res


class EditTemplateIn(BaseModel):
    file: str
    name: str
    kind: str = "other"


@app.post("/api/hr/edits/template")
def hr_edit_to_template(body: EditTemplateIn, u: dict = Depends(user)):
    """Сохранить результат ИИ-правки как шаблон."""
    p = hr.hr_dir() / Path(body.file).name
    if not p.exists() or not p.name.startswith("edit_"):
        raise HTTPException(404, "Файл не найден")
    if not body.name.strip():
        raise db.UserError("Напишите название шаблона")
    tpl_id = hr.save_template(body.name, body.kind, body.name.strip() + ".docx", p.read_bytes())
    db.log(None, "Шаблон из документа", body.name, who(u))
    return hr.template(tpl_id)


@app.post("/api/hr/replace")
async def hr_replace(files: list[UploadFile] = File(...), pairs: str = Form(...), save_as: str = Form(""),
                     kind: str = Form("other"), u: dict = Depends(user)):
    """Правка готовых документов заменами «было → стало». save_as — сохранить результат как шаблон."""
    pp = hr.parse_pairs(pairs)
    if not pp:
        raise db.UserError("Напишите замены по строкам: «Иванов Иван Иванович → {ФИО}»")
    out, counts = [], {}
    for f in files:
        name = f.filename or "документ.docx"
        if not name.lower().endswith(".docx"):
            raise db.UserError(f"{name}: нужен файл Word .docx")
        data, c = hr.replace_text(await f.read(), pp)
        for k, n in c.items():
            counts[k] = counts.get(k, 0) + n
        out.append((name, data))
    if save_as and len(out) == 1:
        tpl_id = hr.save_template(save_as, kind, out[0][0], out[0][1])
        db.log(None, "Шаблон из документа", save_as, who(u))
        return JSONResponse({"template": hr.template(tpl_id), "counts": counts})
    db.log(None, "Правка документов", f"файлов: {len(out)}, замен: {sum(counts.values())}", who(u))
    headers = {"X-Replaced": json.dumps(counts, ensure_ascii=True)}
    if len(out) == 1:
        from urllib.parse import quote
        headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(out[0][0])}"
        return Response(out[0][1], media_type=DOCX, headers=headers)
    buf = BytesIO()
    import zipfile
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in out:
            z.writestr(name, data)
    headers["Content-Disposition"] = "attachment; filename*=UTF-8''%D0%98%D1%81%D0%BF%D1%80%D0%B0%D0%B2%D0%BB%D0%B5%D0%BD%D0%BE.zip"
    return Response(buf.getvalue(), media_type="application/zip", headers=headers)


@app.get("/api/export.xlsx")
def export(status: str = "approved,sent,posted", _: dict = Depends(user)):
    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    ws = wb.active
    ws.title = "Документы"
    head = ["№ в системе", "Вид", "Статус", "Номер", "Дата", "Контрагент", "БИН/ИИН", "ИИК", "БИК",
            "Сумма", "НДС", "Ставка НДС", "КНП", "Назначение", "Договор"]
    ws.append(head)
    lines = wb.create_sheet("Строки")
    lines.append(["№ в системе", "Номер документа", "Наименование", "Количество", "Ед.", "Цена", "Сумма", "НДС"])
    for d in db.list_documents(status=status, limit=5000):
        data = d["data"] or {}
        if not data:
            continue
        party = data["seller"] if d["kind"] in INCOMING else data["buyer"]
        ws.append([d["id"], KINDS.get(d["kind"]), STATUSES.get(d["status"]), data.get("number"), data.get("date"),
                   party.get("name"), party.get("bin"), party.get("iik"), party.get("bik"), data.get("total"),
                   data.get("vat_amount"), data.get("vat_rate"), data.get("knp"), data.get("purpose"),
                   data.get("contract")])
        for ln in data.get("lines") or []:
            lines.append([d["id"], data.get("number"), ln["name"], ln["qty"], ln["unit"], ln["price"],
                          ln["amount"], ln.get("vat_amount")])
    for sheet in (ws, lines):
        for c in sheet[1]:
            c.font = Font(bold=True)
        sheet.freeze_panes = "A2"
        for col in sheet.columns:
            sheet.column_dimensions[col[0].column_letter].width = 18
    buf = BytesIO()
    wb.save(buf)
    return Response(buf.getvalue(),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="buh_{datetime.now():%Y-%m-%d}.xlsx"'})


# ---------- настройки ----------

@app.get("/api/settings")
def settings(_: dict = Depends(admin)):
    out = {k: db.get_setting(k) for k in ("company", "ai", "mail", "onec", "rules")}
    for sec, key in SECRET_FIELDS:
        if out[sec].get(key):
            out[sec][key] = MASK
    out["api_token_set"] = bool(db.get_setting("api_token"))
    return out


@app.put("/api/settings/{key}")
def set_settings(key: str, value: dict, u: dict = Depends(admin)):
    if key not in ("company", "ai", "mail", "onec", "rules"):
        raise HTTPException(404)
    old = db.get_setting(key)
    for sec, field in SECRET_FIELDS:
        if sec == key and value.get(field) == MASK:
            value[field] = old.get(field, "")
    if key == "company" and value.get("bin"):
        from . import kz
        value["bin"] = kz.digits(value["bin"])
        if not kz.check_bin(value["bin"]):
            raise db.UserError("БИН компании не проходит проверку — проверьте цифры")
    db.set_setting(key, {**old, **value})
    db.log(None, "Изменены настройки", key, who(u))
    return {"ok": True}


@app.post("/api/settings/api-token")
def new_token(u: dict = Depends(admin)):
    import secrets
    token = "buh_" + secrets.token_urlsafe(32)
    db.set_setting("api_token", token)
    db.log(None, "Создан новый API-токен", "", who(u))
    return {"token": token}


@app.get("/api/mapping")
def mapping(_: dict = Depends(admin)):
    return db.get_mapping()


@app.put("/api/mapping")
async def set_mapping(request: Request, u: dict = Depends(admin)):
    try:
        value = json.loads(await request.body())
    except json.JSONDecodeError as e:
        raise db.UserError(f"Ошибка в JSON: строка {e.lineno}, позиция {e.colno}: {e.msg}")
    if not isinstance(value.get("documents"), dict):
        raise db.UserError("В сопоставлении должен быть раздел documents")
    db.set_setting("mapping", value)
    db.log(None, "Изменено сопоставление с 1С", "", who(u))
    return {"ok": True}


@app.post("/api/mapping/reset")
def reset_mapping(u: dict = Depends(admin)):
    with db.connect() as con:
        con.execute("DELETE FROM settings WHERE key='mapping'")
    return db.get_mapping()


@app.post("/api/test/{what}")
def test(what: str, _: dict = Depends(admin)):
    if what == "ai":
        return llm.test_connection()
    if what == "mail":
        return mail.test_connection()
    if what == "onec":
        return onec.test_connection()
    if what == "mapping":
        return {"ok": True, "notes": onec.check_mapping()}
    raise HTTPException(404)


@app.post("/api/mail/poll")
def poll_now(_: dict = Depends(user)):
    if not db.get_setting("mail").get("enabled"):
        raise db.UserError("Приём почты выключен (Настройки → Почта)")
    return {"messages": mail.poll()}


@app.get("/api/events")
def events(_: dict = Depends(user)):
    return db.events(limit=300)


# ---------- пользователи ----------

class UserIn(BaseModel):
    username: str
    password: str
    role: str = "operator"
    name: str = ""


@app.get("/api/users")
def users(_: dict = Depends(admin)):
    return db.list_users()


@app.post("/api/users")
def add_user(body: UserIn, u: dict = Depends(admin)):
    db.add_user(body.username, body.password, body.role, body.name)
    db.log(None, "Пользователь сохранён", body.username, who(u))
    return db.list_users()


@app.delete("/api/users/{username}")
def del_user(username: str, u: dict = Depends(admin)):
    if username == u["username"]:
        raise db.UserError("Нельзя удалить самого себя")
    db.delete_user(username)
    return db.list_users()


class PasswordIn(BaseModel):
    old: str
    new: str


@app.post("/api/password")
def password(body: PasswordIn, u: dict = Depends(user)):
    if not db.check_user(u["username"], body.old):
        raise db.UserError("Старый пароль неверный")
    db.add_user(u["username"], body.new, u["role"], u.get("name", ""))
    pw = config.DATA_DIR / "ПАРОЛЬ.txt"
    if pw.exists():
        pw.unlink()
    return {"ok": True}


# ---------- API для других систем ----------

def api_auth(request: Request) -> str:
    token = db.get_setting("api_token")
    got = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
    import hmac
    if not token or not hmac.compare_digest(got, token):
        raise HTTPException(401, "Неверный API-токен")
    return "api"


@app.post("/api/v1/documents")
async def api_create(request: Request, file: UploadFile | None = File(None), kind: str = Form(""),
                     data: str = Form(""), _: str = Depends(api_auth)):
    """Принимает файл (multipart) или готовые данные (поле data — JSON)."""
    if file is not None:
        content = await file.read()
        path = _save_upload(file, content)
        doc_id = db.create_document(source="api", file_name=file.filename, file_path=str(path),
                                    mime=file.content_type or "", created_by="API")
    elif data:
        try:
            raw = json.loads(data)
        except json.JSONDecodeError:
            raise db.UserError("Поле data должно быть JSON")
        k = kind if kind in KINDS else "unknown"
        prepared = _prepare(k, raw)
        prepared["_kind_locked"] = k != "unknown"
        doc_id = db.create_document(source="api", kind=k, status="review", data=prepared, created_by="API")
        pipeline.evaluate(doc_id, k, prepared)
    else:
        raise db.UserError("Передайте file или data")
    db.log(doc_id, "Получен через API", "", "API")
    return {"id": doc_id, "status": db.get_document(doc_id)["status"]}


@app.get("/api/v1/documents/{doc_id}")
def api_status(doc_id: int, _: str = Depends(api_auth)):
    doc = db.get_document(doc_id)
    if not doc:
        raise HTTPException(404)
    return {"id": doc_id, "status": doc["status"], "status_name": STATUSES.get(doc["status"]),
            "kind": doc["kind"], "data": doc["data"], "issues": doc["issues"], "onec": doc["onec"]}


# ---------- страницы ----------

# ---------- мост к 1С (обработка «Подключение BuhFlow») ----------

def local_only(request: Request) -> None:
    host = request.client.host if request.client else ""
    if host not in ("127.0.0.1", "::1", "localhost", "testclient"):
        raise HTTPException(403, "Мост к 1С доступен только с этого компьютера")


@app.post("/api/bridge/hello")
async def bridge_hello(request: Request, _: None = Depends(local_only)):
    try:
        info = json.loads(await request.body() or b"{}")
    except json.JSONDecodeError:
        info = {}
    bridge.hello(info)
    return {"ok": True, "name": "BuhFlow"}


@app.get("/api/bridge/next")
def bridge_next(wait: float = 1.0, _: None = Depends(local_only)):
    item = bridge.next_request(wait)
    if not item:
        return Response(status_code=204)
    return item


@app.post("/api/bridge/result/{req_id}")
async def bridge_result(req_id: int, request: Request, _: None = Depends(local_only)):
    raw = await request.body()
    try:
        result = json.loads(raw.decode("utf-8-sig"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        result = {"status": 500, "body": json.dumps({"odata.error": {"message": {"value": "1С вернула неразборчивый ответ"}}})}
    return {"ok": bridge.put_result(req_id, result)}


@app.get("/api/bridge/status")
def bridge_status(_: dict = Depends(user)):
    return bridge.status()


@app.get("/login")
def login_page():
    return FileResponse(config.STATIC_DIR / "login.html")


@app.get("/")
def index(request: Request):
    if not request.session.get("user"):
        return RedirectResponse("/login")
    return FileResponse(config.STATIC_DIR / "index.html")
