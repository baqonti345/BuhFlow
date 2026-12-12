"""Интеграция с 1С через стандартный интерфейс OData.

Создаёт в 1С НЕПРОВЕДЁННЫЕ документы — проводит их бухгалтер в 1С.
Имена объектов и реквизитов задаются в сопоставлении (mapping), поэтому
подходит и для доработанных конфигураций.
"""
import re
import xml.etree.ElementTree as ET
from datetime import date

import httpx

from . import bridge, db, kz
from .schema import INCOMING

EMPTY_REF = "00000000-0000-0000-0000-000000000000"
PAGE = 500            # строк за один запрос OData при загрузке справочников
ODATA_LIMIT = 20000   # предел строк одного справочника
BRIDGE_LIMIT = 1000   # обработка в 1С отдаёт не больше 1000 строк за запрос


class OneCError(Exception):
    pass


# ---------- подключение ----------

BRIDGE_URL = "http://1c-bridge"


def is_bridge(cfg: dict) -> bool:
    return (cfg.get("mode") or "odata") == "bridge"


def _cfg() -> dict:
    cfg = db.get_setting("onec")
    if is_bridge(cfg):
        return cfg
    if not cfg.get("url"):
        raise OneCError("Не указан адрес 1С (Настройки → 1С)")
    return cfg


def base_url(url: str) -> str:
    url = url.strip().rstrip("/")
    if not url.endswith("standard.odata"):
        url += "/odata/standard.odata"
    return url


class Client:
    def __init__(self, cfg: dict | None = None, transport=None):
        cfg = cfg or _cfg()
        if is_bridge(cfg) and transport is None:
            transport = bridge.Transport()
        self.url = base_url(BRIDGE_URL if is_bridge(cfg) else cfg["url"])
        self.http = httpx.Client(auth=(cfg.get("user") or "", cfg.get("password") or ""),
                                 timeout=60, transport=transport,
                                 headers={"Accept": "application/json"})
        self._meta: dict[str, set[str]] | None = None

    def _check(self, r: httpx.Response) -> dict:
        if r.status_code == 401:
            raise OneCError("1С: неверный логин или пароль")
        if r.status_code == 404:
            raise OneCError(f"1С: не найдено ({r.request.url.path}). Объект не опубликован в OData?")
        if r.status_code >= 400:
            msg = r.text
            try:
                msg = r.json()["odata.error"]["message"]["value"]
            except Exception:
                pass
            raise OneCError(f"1С ответила ошибкой {r.status_code}: {msg[:500]}")
        return r.json() if r.content else {}

    def get(self, path: str, **params) -> dict:
        params.setdefault("$format", "json")
        try:
            return self._check(self.http.get(f"{self.url}/{path}", params=params))
        except httpx.HTTPError as e:
            if self.url.startswith(BRIDGE_URL):
                raise OneCError(f"Нет связи с 1С: {e}")
            raise OneCError(f"Нет связи с 1С ({self.url}): {e}")

    def post(self, path: str, body: dict) -> dict:
        try:
            return self._check(self.http.post(f"{self.url}/{path}", params={"$format": "json"}, json=body))
        except httpx.HTTPError as e:
            raise OneCError(f"Нет связи с 1С: {e}")

    # ---------- метаданные ----------

    def metadata(self) -> dict[str, set[str]]:
        """{имя сущности: {реквизиты}} по $metadata (включая табличные части *_RowType)."""
        if self._meta is not None:
            return self._meta
        try:
            r = self.http.get(f"{self.url}/$metadata", headers={"Accept": "application/xml"})
        except httpx.HTTPError as e:
            raise OneCError(f"Нет связи с 1С: {e}")
        if r.status_code >= 400:
            self._check(r)
        root = ET.fromstring(r.content)
        meta: dict[str, set[str]] = {}
        for el in root.iter():
            tag = el.tag.split("}")[-1]
            if tag in ("EntityType", "ComplexType"):
                props = set()
                for p in el:
                    ptag = p.tag.split("}")[-1]
                    if ptag in ("Property", "NavigationProperty"):
                        props.add(p.get("Name"))
                meta[el.get("Name")] = props
        self._meta = meta
        return meta

    def has_entity(self, entity: str) -> bool:
        return entity in self.metadata()

    def props(self, entity: str) -> set[str]:
        return self.metadata().get(entity, set())

    # ---------- справочники ----------

    def find(self, entity: str, field: str, value) -> str | None:
        if value in (None, ""):
            return None
        if isinstance(value, str) and not re.fullmatch(r"[0-9a-f-]{36}", value):
            literal = "'" + value.replace("'", "''") + "'"
        elif isinstance(value, str):
            literal = f"guid'{value}'"
        else:
            literal = str(value)
        res = self.get(entity, **{"$filter": f"{field} eq {literal} and DeletionMark eq false",
                                  "$select": "Ref_Key", "$top": "1"})
        rows = res.get("value") or []
        return rows[0]["Ref_Key"] if rows else None

    def list(self, entity: str, select: str = "Ref_Key,Description", top: int = 200) -> list[dict]:
        return self.get(entity, **{"$select": select, "$top": str(top),
                                   "$filter": "DeletionMark eq false"}).get("value", [])

    def list_all(self, entity: str, fields: "list[str]") -> "tuple[list[dict], bool]":
        """Все непомеченные на удаление элементы. Возвращает (строки, обрезано ли).

        Запрашиваются только реквизиты, которые есть в 1С. Через обработку в 1С
        постраничная выборка не поддерживается — берём первые BRIDGE_LIMIT.
        """
        props = self.props(entity)
        select = ",".join(["Ref_Key"] + [f for f in fields if f in props and f != "Ref_Key"])
        if self.url.startswith(BRIDGE_URL):
            rows = self.list(entity, select, BRIDGE_LIMIT)
            return rows, len(rows) >= BRIDGE_LIMIT
        rows: list[dict] = []
        while len(rows) < ODATA_LIMIT:
            page = self.get(entity, **{"$select": select, "$top": str(PAGE), "$skip": str(len(rows)),
                                       "$filter": "DeletionMark eq false"}).get("value", [])
            rows += page
            if len(page) < PAGE:
                return rows, False
        return rows, True


# ---------- значения из сопоставления ----------

def _fmt_money(x) -> str:
    return f"{float(x or 0):,.2f}".replace(",", " ")


def context(doc: dict) -> dict:
    d = doc["data"]
    incoming = doc["kind"] in INCOMING
    party = d["seller"] if incoming else d["buyer"]
    dt = d.get("date") or ""
    return {
        **d, "party": party, "doc_id": doc["id"], "today": date.today().isoformat(),
        "contract_kind": "СПоставщиком" if incoming else "СПокупателем",
        "has_vat": bool(d.get("vat_amount")),
        "vat_rate_name": f"{float(d['vat_rate']):g}%" if d.get("vat_rate") and d.get("vat_amount") else "Без НДС",
        "date_ru": ".".join(reversed(dt.split("-"))) if dt else "",
        "total_str": _fmt_money(d.get("total")), "vat_str": _fmt_money(d.get("vat_amount")) if d.get("vat_amount") else "без НДС",
        "turnover_date_or_date": d.get("turnover_date") or d.get("date") or date.today().isoformat(),
        "amount_words": kz.amount_in_words(d.get("total"), d.get("currency") or "KZT"),
    }


def _path(ctx: dict, path: str):
    cur = ctx
    for part in path.split("."):
        cur = cur.get(part) if isinstance(cur, dict) else None
    return cur


def _apply_filter(value, flt: str):
    if flt == "datetime":
        s = str(value or "")
        return (s[:10] + "T00:00:00") if re.match(r"\d{4}-\d{2}-\d{2}", s) else None
    if flt == "number":
        return float(value or 0)
    if flt == "str":
        return "" if value is None else str(value)
    return value


def resolve(spec, ctx: dict, refs: dict):
    """Вычисляет значение из сопоставления."""
    if not isinstance(spec, str):
        return spec
    if spec.startswith("@"):
        return refs.get(spec[1:])
    if spec.startswith("$"):
        path, _, flt = spec[1:].partition("|")
        return _apply_filter(_path(ctx, path), flt)
    if "{" in spec:
        def sub(m):
            v = _path(ctx, m.group(1))
            return "" if v is None else str(v)
        return re.sub(r"\{([\w.]+)\}", sub, spec).strip()
    return spec


def _lookup(client: Client, name: str, spec: dict, ctx: dict, refs: dict, log: list) -> str | None:
    if not spec or not client.has_entity(spec["entity"]):
        return None
    for m in spec.get("match", []):
        if m["field"] not in client.props(spec["entity"]):
            continue
        value = resolve(m["value"], ctx, refs)
        if value in (None, ""):
            continue
        ref = client.find(spec["entity"], m["field"], value)
        if ref:
            return ref
    create = spec.get("create")
    if create:
        body = {}
        for field, s in create.items():
            if field in client.props(spec["entity"]):
                v = resolve(s, ctx, refs)
                if v not in (None, ""):
                    body[field] = v
        if body:
            res = client.post(spec["entity"], body)
            log.append(f"Создан элемент «{body.get('Description', '')}» в {spec['entity']}")
            return res.get("Ref_Key")
    return None


# ---------- отправка документа ----------

def send(doc: dict, client: Client | None = None) -> list[dict]:
    """Создаёт объекты в 1С по сопоставлению. Возвращает список созданных."""
    client = client or Client()
    cfg = db.get_setting("onec")
    mapping = db.get_mapping()
    targets = mapping.get("documents", {}).get(doc["kind"])
    if not targets:
        raise OneCError(f"Для вида «{doc['kind']}» не настроено сопоставление с 1С")
    if not cfg.get("organization_key"):
        # единственная организация в базе — выбираем её сами
        orgs = client.list("Catalog_Организации") if client.has_entity("Catalog_Организации") else []
        if len(orgs) != 1:
            raise OneCError("Не выбрана организация 1С (Настройки → 1С → Организация)")
        cfg = {**cfg, "organization_key": orgs[0]["Ref_Key"], "organization_name": orgs[0].get("Description", "")}
        db.set_setting("onec", cfg)

    created = list(doc.get("onec") or [])  # при повторной отправке не создаём дубли
    ctx = context(doc)
    lookups = mapping.get("lookups", {})
    log: list[str] = []
    refs = {"org": cfg["organization_key"]}
    for name in ("counterparty", "bank", "account", "contract", "vat"):
        refs[name] = _lookup(client, name, lookups.get(name), ctx, refs, log)
    if not refs.get("counterparty"):
        raise OneCError("Не удалось найти или создать контрагента в 1С")

    for i, t in enumerate(targets):
        if i < len(created) and created[i].get("ref"):
            refs[f"prev.{i}"] = created[i]["ref"]
            continue
        entity = t["entity"]
        if not client.has_entity(entity):
            if t.get("optional"):
                log.append(f"Пропущен {t['title']}: {entity} не опубликован в OData")
                created.append({"title": t["title"], "entity": entity, "ref": None, "skipped": True})
                continue
            raise OneCError(f"В 1С нет объекта {entity} (или он не включён в состав OData)")
        props = client.props(entity)
        body = {}
        for field, s in t.get("fields", {}).items():
            v = resolve(s, ctx, refs)
            if v in (None, ""):
                continue
            if field not in props:
                log.append(f"{t['title']}: реквизита «{field}» нет в 1С — пропущен")
                continue
            body[field] = v
        for table, cols in (t.get("tables") or {}).items():
            if table not in props:
                log.append(f"{t['title']}: табличной части «{table}» нет в 1С — строки не перенесены")
                continue
            row_props = client.props(f"{entity}_{table}_RowType") or client.props(f"{entity}_{table}")
            rows = []
            single = cols.get("_rows") == "single"  # одна строка из данных документа, а не по строкам товаров
            cols = {k: v for k, v in cols.items() if not k.startswith("_")}
            lines = [{}] if single else (doc["data"].get("lines") or [])
            for n, line in enumerate(lines, 1):
                lctx = {**ctx, "line": line}
                lrefs = dict(refs)
                for v in cols.values():  # справочники по строке: @item (услуги), @goods (товары)
                    if isinstance(v, str) and v.startswith("@") and v[1:] in lookups and v[1:] not in refs:
                        lrefs[v[1:]] = _lookup(client, v[1:], lookups.get(v[1:]), lctx, refs, log)
                row = {"LineNumber": str(n)}
                for field, s in cols.items():
                    v = resolve(s, lctx, lrefs)
                    if v in (None, "") or (row_props and field not in row_props):
                        continue
                    row[field] = v
                rows.append(row)
            body[table] = rows
        # тип составной ссылки без самой ссылки 1С не примет
        for f in [f for f in body if f.endswith("_Type")]:
            if f[:-5] not in body:
                body.pop(f)
        body.setdefault("Posted", False)
        if "Posted" not in props:
            body.pop("Posted")
        try:
            res = client.post(entity, body)
        except OneCError as e:
            if t.get("optional"):
                log.append(f"Не создан {t['title']}: {e}")
                created.append({"title": t["title"], "entity": entity, "ref": None, "skipped": True})
                continue
            db.update_document(doc["id"], onec=created)
            raise
        item = {"title": t["title"], "entity": entity, "ref": res.get("Ref_Key"),
                "number": res.get("Number", ""), "posted": bool(res.get("Posted"))}
        created.append(item)
        refs[f"prev.{i}"] = item["ref"]
        db.update_document(doc["id"], onec=created)
    if log:
        db.log(doc["id"], "1С: примечания", "\n".join(log))
    return created


def sync_status(doc: dict, client: Client | None = None) -> bool:
    """Проверяет, провёл ли бухгалтер документ в 1С. True — проведён."""
    objs = [o for o in doc.get("onec") or [] if o.get("ref")]
    if not objs:
        return False
    client = client or Client()
    main = objs[0]
    res = client.get(f"{main['entity']}(guid'{main['ref']}')", **{"$select": "Posted,Number,DeletionMark"})
    changed = False
    if res.get("Number") and res.get("Number") != main.get("number"):
        main["number"] = res["Number"]
        changed = True
    if bool(res.get("Posted")) != bool(main.get("posted")):
        main["posted"] = bool(res.get("Posted"))
        changed = True
    if changed:
        db.update_document(doc["id"], onec=doc["onec"])
    return bool(res.get("Posted"))


# ---------- проверка настроек ----------

def check_mapping(client: Client | None = None) -> list[dict]:
    """Сверяет сопоставление с метаданными 1С. Возвращает список замечаний."""
    client = client or Client()
    mapping = db.get_mapping()
    out = []

    def note(level, text):
        out.append({"level": level, "text": text})

    for name, spec in (mapping.get("lookups") or {}).items():
        if not spec:
            continue
        if not client.has_entity(spec["entity"]):
            note("error", f"Справочник {spec['entity']} ({name}) не найден в OData")
            continue
        props = client.props(spec["entity"])
        for m in spec.get("match", []):
            if m["field"] not in props:
                note("warning", f"{spec['entity']}: нет реквизита для поиска «{m['field']}»")
        for f in (spec.get("create") or {}):
            if f not in props:
                note("warning", f"{spec['entity']}: нет реквизита «{f}» — при создании будет пропущен")
    for kind, targets in (mapping.get("documents") or {}).items():
        for t in targets:
            ent = t["entity"]
            if not client.has_entity(ent):
                note("warning" if t.get("optional") else "error",
                     f"{kind}: документ {ent} не найден в OData" + (" (необязательный)" if t.get("optional") else ""))
                continue
            props = client.props(ent)
            for f in t.get("fields", {}):
                if f not in props:
                    note("warning", f"{ent}: нет реквизита «{f}»")
            for table, cols in (t.get("tables") or {}).items():
                if table not in props:
                    note("error", f"{ent}: нет табличной части «{table}»")
                    continue
                rp = client.props(f"{ent}_{table}_RowType") or client.props(f"{ent}_{table}")
                for f in cols:
                    if rp and not f.startswith("_") and f not in rp:
                        note("warning", f"{ent}.{table}: нет реквизита «{f}»")
    if not out:
        note("ok", "Сопоставление полностью совпадает с метаданными 1С")
    return out


def test_connection() -> dict:
    try:
        client = Client()
        meta = client.metadata()
        orgs = client.list("Catalog_Организации") if "Catalog_Организации" in meta else []
        docs = sorted(n for n in meta if n.startswith("Document_") and "_" not in n[len("Document_"):])
        how = "через обработку в 1С" if is_bridge(db.get_setting("onec")) else "по OData"
        return {"ok": True, "message": f"Связь есть ({how}). Доступно объектов: {len(meta)}",
                "organizations": [{"key": o["Ref_Key"], "name": o.get("Description", "")} for o in orgs],
                "documents": docs[:300]}
    except OneCError as e:
        return {"ok": False, "message": str(e)}
    except ET.ParseError:
        return {"ok": False, "message": "1С вернула не метаданные OData. Проверьте адрес публикации"}


# ---------- загрузка справочников из 1С ----------

def _bin_field(spec: dict) -> str:
    for m in (spec or {}).get("match", []):
        if m.get("value") == "$party.bin":
            return m["field"]
    return "ИдентификационныйКодЛичности"


def sync_catalogs(client: Client | None = None) -> dict:
    """Загружает из 1С контрагентов (с банковскими счетами) и номенклатуру.

    В 1С ничего не меняется — только чтение. Справочники в BuhFlow заменяются целиком.
    """
    try:
        client = client or Client()
        lk = db.get_mapping().get("lookups", {})
        cp = lk.get("counterparty") or {"entity": "Catalog_Контрагенты"}
        if not client.has_entity(cp["entity"]):
            return {"ok": False, "message": f"В 1С не опубликован справочник {cp['entity']}"}
        bin_field = _bin_field(cp)
        cut: list[str] = []

        raw, more = client.list_all(cp["entity"], ["Description", "НаименованиеПолное", bin_field])
        if more:
            cut.append("контрагенты")

        banks: dict[str, dict] = {}
        bank_entity = (lk.get("bank") or {}).get("entity", "Catalog_Банки")
        if client.has_entity(bank_entity):
            rows, _ = client.list_all(bank_entity, ["Description", "Code", "БИК"])
            banks = {b["Ref_Key"]: {"bik": b.get("БИК") or b.get("Code") or "", "bank": b.get("Description") or ""}
                     for b in rows}

        accounts: dict[str, list[dict]] = {}
        acc_entity = (lk.get("account") or {}).get("entity", "Catalog_БанковскиеСчета")
        n_acc = 0
        if client.has_entity(acc_entity):
            rows, more = client.list_all(acc_entity, ["НомерСчета", "Owner_Key", "Owner", "Банк_Key"])
            if more:
                cut.append("банковские счета")
            for a in rows:
                owner = a.get("Owner_Key") or a.get("Owner")
                iik = str(a.get("НомерСчета") or "").replace(" ", "").upper()
                if owner and iik:
                    accounts.setdefault(owner, []).append({"iik": iik, **banks.get(a.get("Банк_Key") or "", {})})
                    n_acc += 1

        parties = []
        for c in raw:
            accs = accounts.get(c["Ref_Key"], [])
            first = accs[0] if accs else {}
            parties.append({"key": c["Ref_Key"], "name": c.get("Description") or "",
                            "bin": kz.digits(c.get(bin_field)), "full_name": c.get("НаименованиеПолное") or "",
                            "accounts": accs, "iik": first.get("iik", ""), "bik": first.get("bik", ""),
                            "bank": first.get("bank", "")})

        items = []
        it_entity = (lk.get("item") or {}).get("entity", "Catalog_Номенклатура")
        if client.has_entity(it_entity):
            rows, more = client.list_all(it_entity, ["Description", "НаименованиеПолное", "Услуга"])
            if more:
                cut.append("номенклатура")
            items = [{"key": i["Ref_Key"], "name": i.get("Description") or "",
                      "service": i.get("Услуга")} for i in rows if i.get("Description")]

        db.replace_catalog("party", parties)
        db.replace_catalog("item", items)
        info = {"ts": db.now(), "parties": len(parties), "accounts": n_acc, "items": len(items), "cut": cut}
        db.set_setting("catalog_sync", info)
        msg = f"Загружено из 1С: контрагентов {len(parties)}, их банковских счетов {n_acc}, номенклатуры {len(items)}"
        if cut:
            msg += f". Загружена только часть ({', '.join(cut)}): справочник слишком большой для одного запроса"
        return {"ok": True, "message": msg, **info}
    except OneCError as e:
        return {"ok": False, "message": str(e)}
