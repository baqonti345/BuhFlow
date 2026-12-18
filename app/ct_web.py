"""Модуль договоров: API для сотрудников и портал клиента."""
import json
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from . import config, ct_docx, ct_logic as lg, ct_store as st, db, kz

router = APIRouter()

ROLES = {"admin": "Администратор", "operator": "Бухгалтер", "sales": "Сейлз", "lawyer": "Юрист"}


# ---------- доступ ----------

def ct_user(request: Request) -> dict:
    u = request.session.get("user")
    if not u:
        raise HTTPException(401, "Нужно войти")
    if u["role"] not in ("admin", "sales", "lawyer"):
        raise HTTPException(403, "Договоры доступны сейлзам, юристам и администратору")
    return u


def need(*roles):
    def dep(u: dict = Depends(ct_user)) -> dict:
        if u["role"] not in roles and u["role"] != "admin":
            raise HTTPException(403, "Недостаточно прав для этого действия")
        return u
    return dep


lawyer = need("lawyer")
sales = need("sales")
admin = need()


def who(u: dict) -> str:
    return u.get("name") or u["username"]


def _file(content: bytes, name: str, media: str, inline: bool = False) -> Response:
    return Response(content, media_type=media, headers={
        "Content-Disposition": f"{'inline' if inline else 'attachment'}; filename*=UTF-8''{quote(name)}"})


DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


@router.get("/api/ct/meta")
def meta(u: dict = Depends(ct_user)):
    return {"statuses": st.STATUSES, "change_statuses": st.CHANGE_STATUSES, "party_fields": lg.PARTY_FIELDS,
            "placeholders": ct_docx.KNOWN, "risks": list(lg.RISKS), "role": u["role"], "roles": ROLES}


# ---------- клиенты ----------

@router.get("/api/ct/parties")
def parties(q: str = "", _: dict = Depends(ct_user)):
    if q:
        return st.select("ct_parties", "name LIKE ? OR bin LIKE ?", (f"%{q}%", f"%{q}%"), "name")[:200]
    return st.select("ct_parties", order="name")[:1000]


@router.post("/api/ct/parties")
def add_party(body: dict, u: dict = Depends(sales)):
    pid = lg.save_party(body)
    st.log(None, "Клиент добавлен вручную", body.get("name", ""), who(u))
    return st.get("ct_parties", pid)


@router.put("/api/ct/parties/{pid}")
def edit_party(pid: int, body: dict, u: dict = Depends(sales)):
    lg.save_party({**st.get("ct_parties", pid), **body}, pid)
    return st.get("ct_parties", pid)


@router.post("/api/ct/import/preview")
async def import_preview(file: UploadFile | None = File(None), token: str = Form(""), mapping: str = Form(""),
                         _: dict = Depends(sales)):
    content = await file.read() if file is not None else b""
    if file is not None and len(content) > 20 * 1024 * 1024:
        raise db.UserError("Файл больше 20 МБ")
    return lg.import_preview(file.filename if file else "", content, json.loads(mapping) if mapping else None,
                             "" if file is not None else token)


class ImportIn(BaseModel):
    token: str
    mapping: dict


@router.post("/api/ct/import/commit")
def import_commit(body: ImportIn, u: dict = Depends(sales)):
    return lg.import_commit(body.token, body.mapping, who(u))


@router.get("/api/ct/imports")
def imports(_: dict = Depends(ct_user)):
    return st.select("ct_imports", order="id DESC")[:20]


# ---------- компании группы, услуги ----------

def _company(body: dict) -> dict:
    fields = ("name", "bin", "address", "bank", "bik", "iik", "signer", "basis", "phone", "email", "city",
              "number_prefix", "number_next")
    c = {k: body.get(k) for k in fields if k in body}
    if not (c.get("name") or "").strip():
        raise db.UserError("Укажите наименование компании")
    c["bin"] = kz.digits(c.get("bin"))
    if c["bin"] and not kz.check_bin(c["bin"]):
        raise db.UserError("БИН компании не проходит проверку")
    c["iik"] = kz.normalize_iik(c.get("iik"))
    if c["iik"] and not kz.check_iik(c["iik"]):
        raise db.UserError("ИИК компании неверный")
    c["number_next"] = int(c.get("number_next") or 1)
    return c


@router.get("/api/ct/companies")
def companies(_: dict = Depends(ct_user)):
    return st.select("ct_companies", order="name")


@router.post("/api/ct/companies")
def add_company(body: dict, u: dict = Depends(admin)):
    cid = st.insert("ct_companies", **_company(body))
    st.log(None, "Компания группы добавлена", body.get("name", ""), who(u))
    return st.get("ct_companies", cid)


@router.put("/api/ct/companies/{cid}")
def edit_company(cid: int, body: dict, _: dict = Depends(admin)):
    st.update("ct_companies", cid, **_company({**st.get("ct_companies", cid), **body}))
    return st.get("ct_companies", cid)


def _service(body: dict) -> dict:
    if not (body.get("name") or "").strip():
        raise db.UserError("Укажите наименование услуги")
    rate = body.get("vat_rate")
    return {"name": body["name"].strip(), "description": body.get("description") or "", "unit": body.get("unit") or "усл.",
            "price": float(str(body.get("price") or 0).replace(",", ".").replace(" ", "")),
            "vat_rate": None if rate in ("", None) else int(rate), "company_ids": body.get("company_ids") or []}


@router.get("/api/ct/services")
def services(_: dict = Depends(ct_user)):
    return st.select("ct_services", order="name")


@router.post("/api/ct/services")
def add_service(body: dict, _: dict = Depends(admin)):
    return st.get("ct_services", st.insert("ct_services", **_service(body)))


@router.put("/api/ct/services/{sid}")
def edit_service(sid: int, body: dict, _: dict = Depends(admin)):
    st.update("ct_services", sid, **_service(body))
    return st.get("ct_services", sid)


@router.delete("/api/ct/services/{sid}")
def del_service(sid: int, _: dict = Depends(admin)):
    st.delete("ct_services", sid)
    return {"ok": True}


# ---------- шаблоны ----------

@router.get("/api/ct/templates")
def templates(all: bool = False, _: dict = Depends(ct_user)):
    return st.select("ct_templates", "1=1" if all else "active=1", order="name, version DESC")


@router.post("/api/ct/templates")
async def add_template(file: UploadFile = File(...), name: str = Form(""), company_id: str = Form(""),
                       service_ids: str = Form("[]"), template_id: str = Form(""), u: dict = Depends(admin)):
    if Path(file.filename or "").suffix.lower() != ".docx":
        raise db.UserError("Шаблон загружается в формате Word (.docx)")
    res = lg.save_template(name, file.filename, await file.read(), int(company_id) if company_id else None,
                           json.loads(service_ids or "[]"), int(template_id) if template_id else None)
    st.log(None, "Шаблон загружен", f"{name or file.filename}, версия {res['version']}", who(u))
    return res


@router.put("/api/ct/templates/{tid}")
def edit_template(tid: int, body: dict, _: dict = Depends(admin)):
    st.update("ct_templates", tid, name=body.get("name") or st.get("ct_templates", tid)["name"],
              company_id=body.get("company_id") or None, service_ids=body.get("service_ids") or [],
              active=1 if body.get("active", True) else 0)
    return st.get("ct_templates", tid)


@router.get("/api/ct/templates/{tid}/file")
def template_file(tid: int, _: dict = Depends(ct_user)):
    t = st.get("ct_templates", tid)
    return FileResponse(t["file_path"], filename=t["file_name"] or "template.docx")


@router.get("/api/ct/template-sample")
def template_sample(_: dict = Depends(ct_user)):
    return _file(ct_docx.demo_template(), "Образец_шаблона_договора.docx", DOCX)


# ---------- библиотека пунктов ----------

def _clause(body: dict) -> dict:
    code = (body.get("code") or "").strip().lower()
    if not code or not (body.get("title") or "").strip():
        raise db.UserError("Укажите код и название пункта")
    variants = [v for v in body.get("variants") or [] if (v.get("text") or "").strip()]
    if not variants:
        raise db.UserError("Добавьте хотя бы один вариант формулировки")
    return {"code": code, "title": body["title"].strip(), "category": body.get("category") or "", "variants": variants}


@router.get("/api/ct/clauses")
def clauses(_: dict = Depends(ct_user)):
    return st.select("ct_clauses", order="code")


@router.post("/api/ct/clauses")
def add_clause(body: dict, _: dict = Depends(lawyer)):
    if st.get("ct_clauses", (body.get("code") or "").strip().lower(), "code"):
        raise db.UserError("Пункт с таким кодом уже есть")
    return st.get("ct_clauses", st.insert("ct_clauses", **_clause(body)))


@router.put("/api/ct/clauses/{cid}")
def edit_clause(cid: int, body: dict, _: dict = Depends(lawyer)):
    st.update("ct_clauses", cid, **_clause(body))
    return st.get("ct_clauses", cid)


@router.delete("/api/ct/clauses/{cid}")
def del_clause(cid: int, _: dict = Depends(lawyer)):
    st.delete("ct_clauses", cid)
    return {"ok": True}


# ---------- договоры ----------

def _get(cid: int, u: dict) -> dict:
    c = st.get("ct_contracts", cid)
    if not c:
        raise HTTPException(404, "Договор не найден")
    if u["role"] == "sales" and c["created_by_login"] != u["username"]:
        raise HTTPException(403, "Это договор другого сейлза")
    return c


@router.get("/api/ct/contracts")
def contracts(status: str = "", q: str = "", u: dict = Depends(ct_user)):
    where, args = "1=1", []
    if status:
        where += f" AND status IN ({','.join('?' * len(status.split(',')))})"
        args += status.split(",")
    if u["role"] == "sales":
        where += " AND created_by_login=?"
        args.append(u["username"])
    out = []
    parties_ = {p["id"]: p for p in st.select("ct_parties")}
    comps = {c["id"]: c for c in st.select("ct_companies")}
    with db.connect() as con:
        pend = {r[0]: r[1] for r in con.execute("SELECT contract_id, COUNT(*) FROM ct_changes WHERE status='pending' GROUP BY contract_id")}
    for c in st.select("ct_contracts", where, args, "id DESC"):
        p, co = parties_.get(c["party_id"], {}), comps.get(c["company_id"], {})
        if q and q.lower() not in f"{c['number']} {p.get('name', '')} {p.get('bin', '')} {co.get('name', '')}".lower():
            continue
        out.append({"id": c["id"], "number": c["number"], "date": c["date"], "status": c["status"],
                    "party": p.get("name", ""), "party_bin": p.get("bin", ""), "company": co.get("name", ""),
                    "total": sum(i["amount"] for i in c["items"] or []), "version": c["version"],
                    "pending": pend.get(c["id"], 0), "created_by": c["created_by"], "updated_at": c["updated_at"]})
    return out


class ContractIn(BaseModel):
    company_id: int | None = None
    party_id: int | None = None
    template_id: int | None = None
    date: str = ""
    fields: dict = {}
    items: list[dict] = []
    clauses: dict = {}


def _save_fields(body: ContractIn) -> dict:
    return {"company_id": body.company_id, "party_id": body.party_id, "template_id": body.template_id,
            "date": body.date or db.now()[:10], "fields": body.fields, "items": lg.calc_items(body.items),
            "clauses": body.clauses}


@router.post("/api/ct/contracts")
def create(body: ContractIn, u: dict = Depends(sales)):
    cid = st.insert("ct_contracts", status="draft", created_by=who(u), created_by_login=u["username"],
                    created_at=db.now(), updated_at=db.now(), **_save_fields(body))
    st.log(cid, "Договор создан", "", who(u))
    if body.template_id:
        lg.build(cid, who(u))
    return full(cid, u)


@router.put("/api/ct/contracts/{cid}")
def edit(cid: int, body: ContractIn, u: dict = Depends(sales)):
    c = _get(cid, u)
    if c["status"] != "draft":
        raise db.UserError("Менять стороны и услуги можно только в черновике")
    st.update("ct_contracts", cid, **_save_fields(body))
    if body.template_id:
        lg.build(cid, who(u))
    return full(cid, u)


def _change_view(ch: dict, lab: dict) -> dict:
    ch = dict(ch)
    ch["label"] = lab.get(ch["block_id"]) or (f"новый абзац после «{lab.get(ch['after_block'], 'начала')}»" if ch["kind"] == "insert" else ch["block_id"])
    ch["diff"] = lg.word_diff(ch["old_text"], ch["new_text"])
    return ch


@router.get("/api/ct/contracts/{cid}")
def full(cid: int, u: dict = Depends(ct_user)):
    c = _get(cid, u)
    lab = lg.labels(c["blocks"])
    for v in st.select("ct_versions", "contract_id=?", (cid,), "n DESC"):  # подписи удалённых абзацев
        lab = {**lg.labels(v["blocks"]), **lab}
    c["party"] = st.get("ct_parties", c["party_id"]) if c["party_id"] else None
    c["company"] = st.get("ct_companies", c["company_id"]) if c["company_id"] else None
    c["template"] = st.get("ct_templates", c["template_id"]) if c["template_id"] else None
    c["labels"] = lab
    c["changes"] = [_change_view(ch, lab) for ch in st.select("ct_changes", "contract_id=?", (cid,), "id DESC")]
    c["comments"] = st.select("ct_comments", "contract_id=?", (cid,))
    c["versions"] = [{k: v[k] for k in ("n", "ts", "who", "note")} for v in st.select("ct_versions", "contract_id=?", (cid,), "n DESC")]
    c["events"] = st.events(cid)
    c["links"] = st.links(cid)
    c["missing"] = lg.missing_required(c)
    c["unfilled"] = sorted({k for b in c["blocks"] for k in b.get("unfilled") or []})
    c["pending"] = sum(1 for ch in c["changes"] if ch["status"] == "pending")
    c.pop("base_path", None)
    return c


class LinkIn(BaseModel):
    client_name: str = ""
    email: str = ""
    days: int = 14


def _link_url(request: Request, token: str) -> str:
    return f"{str(request.base_url).rstrip('/')}/portal/{token}"


@router.post("/api/ct/contracts/{cid}/send")
def send(cid: int, body: LinkIn, request: Request, u: dict = Depends(sales)):
    c = _get(cid, u)
    if c["status"] != "draft":
        raise db.UserError("Отправить клиенту можно черновик")
    miss = lg.missing_required(c)
    if miss:
        raise db.UserError("Заполните: " + ", ".join(miss))
    unfilled = sorted({k for b in c["blocks"] for k in b.get("unfilled") or []})
    if unfilled:
        raise db.UserError("В тексте остались незаполненные поля: " + ", ".join(unfilled))
    link = st.create_link(cid, body.client_name or (c.get("party") or {}).get("contact") or "", body.email, body.days, who(u))
    lg.set_status(cid, "client", who(u), f"Ссылка для клиента действует до {link['expires_at'][:10]}")
    return {"url": _link_url(request, link["token"]), **full(cid, u)}


@router.post("/api/ct/contracts/{cid}/links")
def new_link(cid: int, body: LinkIn, request: Request, u: dict = Depends(sales)):
    _get(cid, u)
    link = st.create_link(cid, body.client_name, body.email, body.days, who(u))
    st.log(cid, "Создана ссылка для клиента", f"{body.client_name}, до {link['expires_at'][:10]}", who(u))
    return {"url": _link_url(request, link["token"])}


@router.get("/api/ct/contracts/{cid}/links")
def link_urls(cid: int, request: Request, u: dict = Depends(ct_user)):
    _get(cid, u)
    return [{**lk, "url": _link_url(request, lk["token"])} for lk in st.links(cid)]


@router.delete("/api/ct/contracts/{cid}/links/{token}")
def revoke(cid: int, token: str, u: dict = Depends(sales)):
    _get(cid, u)
    st.update("ct_links", token, "token", revoked=1)
    st.log(cid, "Доступ клиента отозван", "", who(u))
    return {"ok": True}


@router.get("/api/ct/contracts/{cid}/word")
def word(cid: int, for_client: bool = False, u: dict = Depends(ct_user)):
    c = _get(cid, u)
    content, name = lg.export_word(cid)
    if for_client:
        if c["status"] not in ("draft", "client", "client_word"):
            raise db.UserError("Word для клиента выдаётся, пока договор у сейлза или у клиента")
        if c["status"] == "draft" and lg.missing_required(c):
            raise db.UserError("Заполните: " + ", ".join(lg.missing_required(c)))
        st.update("ct_contracts", cid, status="client_word", word_version=c["version"])
        st.log(cid, "Word выдан клиенту", f"версия {c['version']}; правки в портале закрыты до загрузки файла", who(u))
    return _file(content, name, DOCX)


@router.get("/api/ct/contracts/{cid}/pdf")
def pdf(cid: int, u: dict = Depends(ct_user)):
    _get(cid, u)
    content, name = lg.export_pdf(cid)
    return _file(content, name, "application/pdf", inline=True)


@router.post("/api/ct/contracts/{cid}/upload-word")
async def upload_word(cid: int, file: UploadFile = File(...), version: str = Form(""), u: dict = Depends(ct_user)):
    _get(cid, u)
    content = await file.read()
    if len(content) > 20 * 1024 * 1024:
        raise db.UserError("Файл больше 20 МБ")
    return lg.compare_upload(cid, content, who(u), int(version) if version else None)


class DecideIn(BaseModel):
    action: str
    text: str = ""
    comment: str = ""


@router.post("/api/ct/contracts/{cid}/changes/{chid}")
def decide(cid: int, chid: int, body: DecideIn, u: dict = Depends(lawyer)):
    _get(cid, u)
    lg.decide(cid, chid, body.action, who(u), body.text, body.comment)
    return full(cid, u)


@router.post("/api/ct/contracts/{cid}/accept-all")
def accept_all(cid: int, u: dict = Depends(lawyer)):
    _get(cid, u)
    n = 0
    for ch in lg.pending(cid):
        if not ch["conflict"]:
            lg.decide(cid, ch["id"], "accept", who(u))
            n += 1
    return {"accepted": n, **full(cid, u)}


class BlockIn(BaseModel):
    text: str = ""
    code: str = ""
    index: int = 0


@router.post("/api/ct/contracts/{cid}/blocks/{bid}")
def edit_block(cid: int, bid: str, body: BlockIn, u: dict = Depends(lawyer)):
    _get(cid, u)
    if body.code:
        cl = st.get("ct_clauses", body.code, "code")
        if not cl or body.index >= len(cl["variants"]):
            raise db.UserError("Вариант не найден")
        lg.lawyer_edit(cid, bid, cl["variants"][body.index]["text"], who(u),
                       f"Подставлен вариант «{cl['variants'][body.index]['name']}» ({cl['title']})")
    else:
        lg.lawyer_edit(cid, bid, body.text, who(u))
    return full(cid, u)


class CommentIn(BaseModel):
    block_id: str | None = None
    change_id: int | None = None
    text: str
    internal: bool = False


@router.post("/api/ct/contracts/{cid}/comments")
def comment(cid: int, body: CommentIn, u: dict = Depends(ct_user)):
    _get(cid, u)
    if not body.text.strip():
        raise db.UserError("Пустой комментарий")
    st.insert("ct_comments", contract_id=cid, block_id=body.block_id, change_id=body.change_id, author=who(u),
              role=u["role"], text=body.text.strip(), internal=int(body.internal), ts=db.now())
    return full(cid, u)


class StatusIn(BaseModel):
    action: str
    comment: str = ""


@router.post("/api/ct/contracts/{cid}/status")
def status(cid: int, body: StatusIn, u: dict = Depends(ct_user)):
    c = _get(cid, u)
    s, role, a = c["status"], u["role"], body.action
    is_lawyer = role in ("lawyer", "admin")
    rules = {  # действие: (из каких статусов, в какой, кто может)
        "return_client": (("review",), "client", is_lawyer),
        "approve": (("review",), "agreed", is_lawyer),
        "reopen": (("agreed",), "review", is_lawyer),
        "to_review": (("client", "client_word"), "review", True),
        "signing": (("agreed",), "signing", True),
        "cancel": (("draft", "client", "client_word", "review", "agreed", "signing"), "cancelled", True),
    }
    if a not in rules:
        raise HTTPException(404)
    frm, to, allowed = rules[a]
    if not allowed:
        raise HTTPException(403, "Это решение принимает юрист")
    if s not in frm:
        raise db.UserError(f"Из статуса «{st.STATUSES[s]}» это действие недоступно")
    if a == "approve" and lg.pending(cid):
        raise db.UserError("Сначала примите решение по всем правкам")
    if body.comment:
        st.insert("ct_comments", contract_id=cid, block_id=None, author=who(u), role=role, text=body.comment,
                  internal=0, ts=db.now())
    lg.set_status(cid, to, who(u), body.comment)
    return full(cid, u)


@router.post("/api/ct/contracts/{cid}/signed")
async def signed(cid: int, file: UploadFile | None = File(None), u: dict = Depends(ct_user)):
    c = _get(cid, u)
    if c["status"] != "signing":
        raise db.UserError("Отметить подписанным можно договор на подписании")
    path = ""
    if file is not None:
        path = str(ct_docx.save_file(lg.CT_DIR / str(cid) / "signed", file.filename or "signed.pdf", await file.read()))
    st.update("ct_contracts", cid, signed_path=path)
    lg.set_status(cid, "signed", who(u), "Подписанный файл загружен" if path else "")
    return full(cid, u)


@router.get("/api/ct/contracts/{cid}/signed-file")
def signed_file(cid: int, u: dict = Depends(ct_user)):
    c = _get(cid, u)
    if not c["signed_path"] or not Path(c["signed_path"]).exists():
        raise HTTPException(404, "Файла нет")
    return FileResponse(c["signed_path"], filename=Path(c["signed_path"]).name.split("_", 3)[-1])


@router.get("/api/ct/contracts/{cid}/versions/{n}")
def version(cid: int, n: int, u: dict = Depends(ct_user)):
    _get(cid, u)
    return lg.version_blocks(cid, n)


@router.get("/api/ct/contracts/{cid}/compare")
def compare(cid: int, a: int, b: int, u: dict = Depends(ct_user)):
    _get(cid, u)
    return lg.compare_versions(cid, a, b)


# ---------- портал клиента ----------

def _link(token: str) -> dict:
    link = st.link_by_token(token)
    if not link:
        raise HTTPException(404, "Ссылка недействительна или срок её действия истёк. Обратитесь к менеджеру")
    return link


def _portal(token: str) -> dict:
    link = _link(token)
    st.update("ct_links", token, "token", last_seen=db.now())
    c = st.get("ct_contracts", link["contract_id"])
    lab = lg.labels(c["blocks"])
    company = st.get("ct_companies", c["company_id"]) or {}
    party = st.get("ct_parties", c["party_id"]) or {}
    changes = [ch for ch in st.select("ct_changes", "contract_id=? AND source IN ('portal','word')", (c["id"],), "id DESC")
               if ch["status"] != "superseded"]
    return {
        "number": c["number"], "date": c["date"], "status": c["status"], "status_name": st.STATUSES[c["status"]],
        "version": c["version"], "company": company.get("name", ""), "party": party.get("name", ""),
        "client_name": link["client_name"], "expires_at": link["expires_at"], "blocks": c["blocks"], "labels": lab,
        "can_edit": c["status"] == "client",
        "changes": [{"id": ch["id"], "kind": ch["kind"], "block_id": ch["block_id"], "after_block": ch["after_block"],
                     "label": lab.get(ch["block_id"]) or ("новый абзац" if ch["kind"] == "insert" else "удалённый абзац"),
                     "status": ch["status"], "status_name": st.CHANGE_STATUSES[ch["status"]],
                     "diff": lg.word_diff(ch["old_text"], ch["new_text"]), "decision": ch["decision"],
                     "ts": ch["ts"]} for ch in changes],
        "comments": [{k: cm[k] for k in ("id", "block_id", "author", "role", "text", "ts")}
                     for cm in st.select("ct_comments", "contract_id=? AND internal=0", (c["id"],))],
    }


@router.get("/portal/{token}")
def portal_page(token: str):
    return FileResponse(config.STATIC_DIR / "portal.html")


@router.get("/api/portal/{token}")
def portal(token: str):
    return _portal(token)


class PortalChangeIn(BaseModel):
    kind: str = "edit"
    block_id: str | None = None
    text: str = ""


@router.post("/api/portal/{token}/changes")
def portal_change(token: str, body: PortalChangeIn):
    link = _link(token)
    if body.kind not in ("edit", "insert", "delete"):
        raise HTTPException(400)
    if len(body.text) > 20000:
        raise db.UserError("Слишком длинный текст")
    c = st.get("ct_contracts", link["contract_id"])
    lg.portal_change(c, link, body.kind, body.block_id, body.text)
    st.log(c["id"], "Клиент предложил правку", f"{link['client_name'] or 'Клиент'}: "
           f"{ {'edit': 'изменение', 'insert': 'новый абзац', 'delete': 'удаление'}[body.kind]}", "портал")
    return _portal(token)


@router.delete("/api/portal/{token}/changes/{chid}")
def portal_withdraw(token: str, chid: int):
    link = _link(token)
    ch = st.get("ct_changes", chid)
    if not ch or ch["contract_id"] != link["contract_id"] or ch["source"] != "portal" or ch["status"] != "pending":
        raise db.UserError("Эту правку уже нельзя отозвать")
    if st.get("ct_contracts", link["contract_id"])["status"] != "client":
        raise db.UserError("Договор уже на проверке")
    st.update("ct_changes", chid, status="superseded", decision="Отозвана клиентом", decided_at=db.now())
    return _portal(token)


class PortalCommentIn(BaseModel):
    block_id: str | None = None
    text: str


@router.post("/api/portal/{token}/comments")
def portal_comment(token: str, body: PortalCommentIn):
    link = _link(token)
    if not body.text.strip() or len(body.text) > 5000:
        raise db.UserError("Комментарий пустой или слишком длинный")
    c = st.get("ct_contracts", link["contract_id"])
    if c["status"] in ("signed", "cancelled"):
        raise db.UserError("Договор закрыт")
    st.insert("ct_comments", contract_id=c["id"], block_id=body.block_id, author=link["client_name"] or "Клиент",
              role="client", text=body.text.strip(), internal=0, ts=db.now())
    return _portal(token)


@router.get("/api/portal/{token}/word")
def portal_word(token: str):
    link = _link(token)
    c = st.get("ct_contracts", link["contract_id"])
    content, name = lg.export_word(c["id"])
    if c["status"] == "client":
        st.update("ct_contracts", c["id"], status="client_word", word_version=c["version"])
        st.log(c["id"], "Клиент скачал Word", f"версия {c['version']}; правки в портале закрыты до загрузки файла",
               link["client_name"] or "Клиент")
    return _file(content, name, DOCX)


@router.get("/api/portal/{token}/pdf")
def portal_pdf(token: str):
    link = _link(token)
    content, name = lg.export_pdf(link["contract_id"])
    return _file(content, name, "application/pdf", inline=True)


@router.post("/api/portal/{token}/submit")
def portal_submit(token: str):
    link = _link(token)
    c = st.get("ct_contracts", link["contract_id"])
    if c["status"] != "client":
        raise db.UserError("Договор сейчас не у вас на согласовании")
    n = len(lg.pending(c["id"]))
    lg.set_status(c["id"], "review", link["client_name"] or "Клиент",
                  f"Отправлен на проверку из портала. Правок: {n}" if n else "Клиент согласен без правок")
    return _portal(token)
