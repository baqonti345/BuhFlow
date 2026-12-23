"""Проверка БИН/ИИН по государственным реестрам Казахстана.

- eGov, открытые данные, набор gbd_ul (юрлица, филиалы, представительства): нужен ключ data.egov.kz.
- КГД, «Поиск налогоплательщика» и «Поиск плательщика НДС»: нужен X-Portal-Token, его выдаёт КГД.
  Описание: https://kgd.gov.kz/ru/pages/info-services/find-taxpayer

Наружу уходит только БИН/ИИН. Открытого сервиса «чей это ИИК» нет: счёт проверяется контрольными
цифрами, кодом банка и счетами контрагента в 1С.
"""
import json
import re
import threading
import time
from datetime import date
from difflib import SequenceMatcher

import httpx

from . import db, kz

EGOV_URL = "https://data.egov.kz/api/v4/gbd_ul/v1"
PAUSE = 1.5          # секунд между запросами, чтобы реестр нас не заблокировал
TRIES = 3
_lock = threading.Lock()
_last = [0.0]
_transport = None    # подмена сети в тестах


class RegistryError(Exception):
    pass


def _request(method: str, url: str, **kw):
    err = ""
    for attempt in range(TRIES):
        with _lock:
            wait = PAUSE - (time.time() - _last[0])
            if wait > 0 and _transport is None:
                time.sleep(wait)
            _last[0] = time.time()
        try:
            with httpx.Client(timeout=12, transport=_transport, follow_redirects=True) as c:
                r = c.request(method, url, **kw)
            if r.status_code == 200:
                return r.json() if r.content.strip() else None
            try:
                body = json.dumps(r.json(), ensure_ascii=False)[:200]
            except ValueError:
                body = ""
            err = f"код {r.status_code} {body}".strip()
            if r.status_code in (400, 401, 404) or (r.status_code == 403 and body):
                break       # ключ неверный или запрос неправильный: повторять бесполезно
        except httpx.HTTPError as e:
            err = type(e).__name__      # без текста ошибки: в адресе запроса есть ключ
        except ValueError:
            err = "ответ не в формате JSON"
    raise RegistryError(err)


def _egov(bin_: str, cfg: dict) -> dict:
    source = json.dumps({"size": 20, "query": {"bool": {"must": [{"match": {"bin": bin_}}]}}})
    got = _request("GET", EGOV_URL, params={"apiKey": cfg["egov_key"], "source": source})
    if isinstance(got, dict):
        if "data" not in got:
            raise RegistryError(str(got.get("error") or "неожиданный ответ"))
        got = got["data"]
    rows = [r for r in got or [] if kz.digits(r.get("bin")) == bin_]
    if not rows:
        return {"state": "not_found", "source": "eGov"}
    active = [r for r in rows if "зарегистрирован" in str(r.get("statusru") or "").lower()
              and "не зарег" not in str(r.get("statusru") or "").lower()]
    r = max(active or rows, key=lambda x: str(x.get("datereg") or ""))
    return {"state": "ok" if active else "inactive", "source": "eGov", "name": r.get("nameru") or r.get("namekz") or "",
            "status": r.get("statusru") or "", "address": r.get("addressru") or "", "director": r.get("director") or ""}


def _kgd_headers(cfg: dict) -> dict:
    return {"X-Portal-Token": cfg["kgd_token"]}


def _kgd_taxpayer(bin_: str, cfg: dict) -> dict:
    url = cfg["kgd_url"].rstrip("/") + "/services/isnaportalsync/public/taxpayer-data"
    got = _request("GET", url, headers=_kgd_headers(cfg), params={
        "taxpayerCode": bin_, "taxpayerType": "UL" if kz.is_legal_entity(bin_) else "IP", "print": "false"})
    if not isinstance(got, dict) or "taxpayerPortalSearchResponses" not in got:
        raise RegistryError("неожиданный ответ КГД")
    rows = [r for r in got["taxpayerPortalSearchResponses"] or [] if kz.digits(r.get("code")) == bin_]
    if not rows:
        return {"state": "not_found", "source": "КГД"}
    active = [r for r in rows if not r.get("endDate")]
    r = (active or rows)[0]
    return {"state": "ok" if active else "inactive", "source": "КГД", "name": r.get("name") or "",
            "status": "На учёте" if active else ((r.get("endReason") or {}).get("ru") or f"Снят с учёта {r['endDate']}")}


def _kgd_vat(bin_: str, cfg: dict) -> dict:
    url = cfg["kgd_url"].rstrip("/") + "/services/isnaportalsync/public/search-payer-data"
    got = _request("POST", url, headers=_kgd_headers(cfg), json={"taxpayerCode": bin_})
    if isinstance(got, list):
        got = got[0] if got else None
    if not got or not got.get("ndsRegistrationDate"):
        return {"payer": False}
    return {"payer": True, "from": str(got["ndsRegistrationDate"])[:10], "to": str(got.get("ndsDeregistrationDate") or "")[:10]}


def enabled() -> bool:
    c = db.get_setting("registry")
    return bool((c["egov_enabled"] and c["egov_key"]) or (c["kgd_enabled"] and c["kgd_token"]))


def cached(bin_: str) -> dict | None:
    bin_ = kz.digits(bin_)
    return db.registry_get(bin_, float(db.get_setting("registry").get("cache_days") or 14)) if bin_ else None


def lookup(bin_: str, force: bool = False) -> dict:
    """state: ok / not_found / inactive / unavailable / off."""
    bin_ = kz.digits(bin_)
    if not enabled() or not kz.check_bin(bin_):
        return {"state": "off"}
    old = None if force else cached(bin_)
    if old and old["state"] != "unavailable":
        return old
    cfg = db.get_setting("registry")
    out, errors = {"state": "off"}, []
    providers = []
    if cfg["egov_enabled"] and cfg["egov_key"] and kz.is_legal_entity(bin_):    # ИП в наборе gbd_ul нет
        providers.append(("eGov", _egov))
    if cfg["kgd_enabled"] and cfg["kgd_token"]:
        providers.append(("КГД", _kgd_taxpayer))
    for name, fn in providers:
        try:
            got = fn(bin_, cfg)
        except RegistryError as e:
            errors.append(f"{name}: {e}")
            continue
        out = got
        if got["state"] != "not_found":
            break
    if out["state"] == "off" and errors:
        out = {"state": "unavailable", "error": "; ".join(errors)}
    if cfg["kgd_enabled"] and cfg["kgd_token"] and out["state"] == "ok":
        try:
            out["vat"] = _kgd_vat(bin_, cfg)
        except RegistryError as e:
            out["vat_error"] = str(e)
    db.registry_put(bin_, out)
    return out


_FORMS = (r"товарищество\s+с\s+ограниченной\s+ответственностью|акционерное\s+общество|индивидуальный\s+предприниматель|"
          r"жауапкершілігі\s+шектеулі\s+серіктестігі|крестьянское\s+хозяйство|\b(?:тоо|ао|ип|жшс|оо|гкп|рги|ргп|кх|llp)\b")


def _core(name: str) -> str:
    return re.sub(r"[\W_]+", "", re.sub(_FORMS, " ", str(name or "").lower().replace("ё", "е")))


def same_name(a: str, b: str) -> bool:
    x, y = _core(a), _core(b)
    if not x or not y:
        return True
    return x in y or y in x or SequenceMatcher(None, x, y).ratio() >= 0.75


def issues(side: str, who: str, party: dict, data: dict) -> list[dict]:
    """Замечания по последнему ответу реестра. В сеть не ходит."""
    r = cached(party.get("bin"))
    if not r or not enabled():
        return []
    out = []

    def add(level, field, text):
        out.append({"level": level, "field": field, "text": text})
    src = r.get("source", "")
    if r["state"] == "not_found":
        add("warning", f"{side}.bin", f"БИН/ИИН {who} не найден в реестре {src}")
    elif r["state"] == "inactive":
        add("error", f"{side}.bin", f"По реестру {src} {who} не действует: {r.get('status')}")
    elif r["state"] == "unavailable":
        add("warning", f"{side}.bin", f"Реестр не ответил, БИН/ИИН {who} не проверен ({r.get('error')})")
    elif r["state"] == "ok" and not same_name(party.get("name"), r.get("name")):
        add("warning", f"{side}.name", f"В реестре {src} под этим БИН другое название: {r['name']}")
    vat = r.get("vat")
    if vat and side == "seller" and float(data.get("vat_amount") or 0) > 0:
        day = data.get("turnover_date") or data.get("date") or date.today().isoformat()
        if not vat["payer"] or day < vat["from"] or (vat["to"] and day >= vat["to"]):
            add("warning", "vat_amount", "В документе есть НДС, но поставщик на эту дату не плательщик НДС по данным КГД")
    return out


def test(cfg_bin: str = "") -> dict:
    """Кнопка «Проверить»: ищем свою компанию."""
    if not enabled():
        return {"ok": False, "message": "Включите реестр и укажите ключ"}
    if not kz.check_bin(cfg_bin):
        return {"ok": False, "message": "Сначала укажите БИН своей компании (Настройки → Компания): проверим на нём"}
    r = lookup(cfg_bin, force=True)
    text = {"ok": f"Работает. {r.get('source')}: {r.get('name')}, {r.get('status')}",
            "not_found": f"Реестр ответил, но вашего БИН в нём нет ({r.get('source')})",
            "inactive": f"Реестр ответил: {r.get('name')}, {r.get('status')}",
            "unavailable": f"Нет ответа: {r.get('error')}",
            "off": "Для ИИН и ИП нужен доступ КГД: в реестре eGov только юрлица"}[r["state"]]
    return {"ok": r["state"] in ("ok", "not_found", "inactive"), "message": text}
