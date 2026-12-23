"""Проверки документа: обязательные поля, реквизиты, арифметика, НДС, дубли.

Проверки детерминированные — ИИ только заполняет поля, а правильность
считает программа. Ошибки (error) не дают отправить документ в 1С,
предупреждения (warning) — повод присмотреться.
"""
from . import db, kz, registry
from .schema import FIELD_NAMES, INCOMING, OUTGOING, REQUIRED, get_path


def _issue(level: str, field: str, text: str) -> dict:
    return {"level": level, "field": field, "text": text}


def missing_fields(kind: str, data: dict) -> list[str]:
    out = []
    for path in REQUIRED.get(kind, []):
        val = get_path(data, path)
        if val in (None, "", 0, 0.0, []):
            out.append(path)
    return out


def check(doc_id: int, kind: str, data: dict) -> list[dict]:
    issues: list[dict] = []
    company = db.get_setting("company")

    if kind == "unknown":
        issues.append(_issue("error", "kind", "Не удалось определить вид документа — выберите вручную"))

    for path in missing_fields(kind, data):
        issues.append(_issue("error", path, f"Не заполнено: {FIELD_NAMES.get(path, path)}"))

    # реквизиты сторон
    for side, title in (("seller", "поставщика"), ("buyer", "покупателя")):
        p = data.get(side) or {}
        if p.get("bin") and not kz.check_bin(p["bin"]):
            issues.append(_issue("error", f"{side}.bin", f"БИН/ИИН {title} {p['bin']} не проходит проверку контрольного разряда"))
        if p.get("iik") and not kz.check_iik(p["iik"]):
            # ошибка — только счёт, на который мы платим (поставщик во входящих); остальное — предупреждение
            level = "error" if side == "seller" and kind in INCOMING else "warning"
            if kz.iik_format_ok(p["iik"]):
                text = (f"ИИК {title} {p['iik']} не проходит проверку контрольных цифр — "
                        "вероятно, опечатка, сверьте со счётом")
            else:
                text = f"ИИК {title} {p['iik']} неверного формата: нужно KZ и ещё 18 символов (всего 20)"
            issues.append(_issue(level, f"{side}.iik", text))
        if p.get("bik") and not kz.check_bik(p["bik"]):
            issues.append(_issue("warning", f"{side}.bik", f"БИК {title} «{p['bik']}» нестандартный (ожидается 8 символов, например HSBKKZKX)"))
        by_iik = kz.bik_by_iik(p.get("iik")) if kz.check_iik(p.get("iik")) else ""
        if by_iik and p.get("bik") and kz.check_bik(p["bik"]) and p["bik"] != by_iik:
            issues.append(_issue("warning", f"{side}.bik", f"БИК {title} {p['bik']} не от того банка, что в ИИК: "
                                                           f"по счёту должен быть {by_iik}"))
        if p.get("kbe") and not kz.check_kbe(p["kbe"]):
            issues.append(_issue("warning", f"{side}.kbe", f"КБе {title} «{p['kbe']}» нестандартный (две цифры, например 17)"))

    # наша компания в документе
    our = kz.digits(company.get("bin"))
    if our:
        sides = {data["seller"].get("bin"), data["buyer"].get("bin")}
        if kind in INCOMING and data["buyer"].get("bin") and data["buyer"]["bin"] != our:
            issues.append(_issue("warning", "buyer.bin", "Покупатель в документе — не наша компания. Проверьте, нам ли выставлен документ"))
        if kind in OUTGOING and data["seller"].get("bin") and data["seller"]["bin"] != our:
            issues.append(_issue("warning", "seller.bin", "Продавец в документе — не наша компания"))
        if our not in sides and kind != "invoice_out" and any(sides - {""}):
            issues.append(_issue("warning", "kind", "БИН нашей компании не найден в документе"))

    # арифметика по строкам
    lines = data.get("lines") or []
    for i, ln in enumerate(lines, 1):
        calc = round(float(ln.get("qty") or 0) * float(ln.get("price") or 0), 2)
        if ln.get("amount") and calc and abs(calc - float(ln["amount"])) > max(1.0, 0.005 * calc):
            issues.append(_issue("warning", f"lines.{i - 1}.amount",
                                 f"Строка {i}: {ln.get('qty')} × {ln.get('price')} = {calc}, а в документе {ln['amount']}"))
    if lines and data.get("total"):
        s = round(sum(float(l.get("amount") or 0) for l in lines), 2)
        total = float(data["total"])
        vat = float(data.get("vat_amount") or 0)
        # итог совпадает с суммой строк, либо сумма строк без НДС + НДС
        if abs(s - total) > 1 and abs(s + vat - total) > 1:
            issues.append(_issue("error", "total", f"Сумма строк {s:,.2f} не сходится с итогом {total:,.2f}".replace(",", " ")))

    # НДС
    rate = data.get("vat_rate")
    vat = float(data.get("vat_amount") or 0)
    total = float(data.get("total") or 0)
    if rate is not None and rate not in kz.VAT_RATES:
        issues.append(_issue("warning", "vat_rate", f"Ставка НДС {rate}% нестандартная для Казахстана (16% с 2026 г.)"))
    if rate and vat and total:
        expected = round(total * rate / (100 + rate), 2)
        expected_top = round((total - vat) * rate / 100, 2)
        if abs(expected - vat) > 1 and abs(expected_top - vat) > 1:
            issues.append(_issue("warning", "vat_amount", f"НДС {vat:,.2f} не соответствует ставке {rate:g}% (ожидалось ≈ {expected:,.2f})".replace(",", " ")))
    if rate == 12 and str(data.get("date", "")) >= "2026-01-01":
        issues.append(_issue("warning", "vat_rate", "Ставка 12% в документе 2026 года — с 01.01.2026 базовая ставка НДС 16%"))

    # платёжные реквизиты
    if data.get("knp") and not kz.check_knp(data["knp"]):
        issues.append(_issue("warning", "knp", "КНП должен состоять из 3 цифр"))

    # сверка с справочником контрагентов 1С (если он загружен)
    issues += _check_catalog(kind, data)

    # ответ госреестра (сам запрос делается при распознавании и сохранении)
    cp = "seller" if kind in INCOMING else "buyer" if kind in OUTGOING else None
    if cp and (data.get(cp) or {}).get("bin"):
        issues += registry.issues(cp, "поставщик" if cp == "seller" else "покупатель", data[cp], data)

    # дубли
    party = data["seller"]["bin"] if kind in INCOMING else data["buyer"]["bin"]
    dups = db.find_duplicates(doc_id, party, data.get("number", ""), data.get("date", ""), data.get("total", 0))
    if dups:
        issues.append(_issue("error", "number", "Похоже на дубль документа №" + ", №".join(map(str, dups))))
    return issues


def _check_catalog(kind: str, data: dict) -> list[dict]:
    side = "seller" if kind in INCOMING else "buyer" if kind in OUTGOING else None
    if not side or not db.catalog_count("party"):
        return []
    p = data.get(side) or {}
    bin_ = kz.digits(p.get("bin"))
    if not bin_ or not kz.check_bin(bin_):
        return []
    who = "поставщика" if side == "seller" else "покупателя"
    known = db.catalog_party(bin_)
    if not known:
        if registry.enabled() and (registry.cached(bin_) or {}).get("state") == "ok":
            return []       # новый контрагент, но реестр его подтвердил
        return [_issue("warning", f"{side}.bin",
                       f"Контрагента с БИН {bin_} нет в справочнике 1С — при отправке он будет создан. "
                       "Проверьте, что это новый контрагент")]
    iik = str(p.get("iik") or "").replace(" ", "").upper()
    accs = [a["iik"] for a in known.get("accounts", [])]
    if iik and accs and iik not in accs:
        text = (f"ИИК {who} {iik} нет среди его счетов в 1С ({', '.join(accs[:3])}). "
                "Если реквизиты сменились, подтвердите это у контрагента по телефону")
        return [_issue("warning", f"{side}.iik", text)]
    return []


def has_errors(issues: list[dict]) -> bool:
    return any(i["level"] == "error" for i in issues)
