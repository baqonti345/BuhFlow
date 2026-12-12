"""Имитация 1С с опубликованным OData — для тестов без настоящей базы."""
import json
import re
import uuid
from urllib.parse import unquote

import httpx

ENTITIES = {
    "Catalog_Организации": ["Ref_Key", "Description", "DeletionMark"],
    "Catalog_Контрагенты": ["Ref_Key", "Description", "DeletionMark", "НаименованиеПолное", "ИдентификационныйКодЛичности"],
    "Catalog_Номенклатура": ["Ref_Key", "Description", "DeletionMark", "НаименованиеПолное"],
    "Catalog_БанковскиеСчета": ["Ref_Key", "Description", "DeletionMark", "НомерСчета", "Owner_Key", "Банк_Key"],
    "Catalog_Банки": ["Ref_Key", "Description", "DeletionMark", "Code"],
    "Catalog_ДоговорыКонтрагентов": ["Ref_Key", "Description", "DeletionMark", "Owner_Key"],
    "Document_ПлатежноеПоручениеИсходящее": ["Ref_Key", "Number", "Date", "Posted", "DeletionMark", "Организация_Key",
                                             "Контрагент_Key", "СуммаДокумента", "НазначениеПлатежа", "Комментарий",
                                             "КодНазначенияПлатежа", "СчетКонтрагента_Key", "РасшифровкаПлатежа"],
    "Document_ПоступлениеТоваровУслуг": ["Ref_Key", "Number", "Date", "Posted", "DeletionMark", "Организация_Key",
                                         "Контрагент_Key", "СуммаДокумента", "Комментарий", "НомерВходящегоДокумента",
                                         "ДатаВходящегоДокумента", "СуммаВключаетНДС", "Услуги"],
}
ROWTYPES = {"Document_ПлатежноеПоручениеИсходящее_РасшифровкаПлатежа_RowType":
            ["LineNumber", "ДоговорКонтрагента_Key", "СуммаПлатежа", "СуммаВзаиморасчетов", "СуммаНДС"],
            "Document_ПоступлениеТоваровУслуг_Услуги_RowType":
            ["LineNumber", "Номенклатура_Key", "Содержание", "Количество", "Цена", "Сумма", "СуммаНДС"]}


class Fake1C:
    def __init__(self):
        self.store: dict[str, dict[str, dict]] = {e: {} for e in ENTITIES}
        self.org = str(uuid.uuid4())
        self.store["Catalog_Организации"][self.org] = {"Ref_Key": self.org, "Description": "ТОО Наша", "DeletionMark": False}
        self.posts: list[tuple[str, dict]] = []
        self.counter = 0

    def metadata(self) -> bytes:
        types = "".join(
            f'<EntityType Name="{n}">' + "".join(f'<Property Name="{p}"/>' for p in props) + "</EntityType>"
            for n, props in ENTITIES.items())
        types += "".join(
            f'<ComplexType Name="{n}">' + "".join(f'<Property Name="{p}"/>' for p in props) + "</ComplexType>"
            for n, props in ROWTYPES.items())
        return (f'<?xml version="1.0"?><edmx:Edmx xmlns:edmx="http://schemas.microsoft.com/ado/2007/06/edmx">'
                f'<edmx:DataServices><Schema xmlns="http://schemas.microsoft.com/ado/2009/11/edm" Namespace="StandardODATA">'
                f'{types}</Schema></edmx:DataServices></edmx:Edmx>').encode()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = unquote(request.url.path).split("standard.odata/")[-1]
        if path == "$metadata":
            return httpx.Response(200, content=self.metadata())
        m = re.match(r"^(\w+)\(guid'([0-9a-f-]+)'\)$", path)
        if m:
            obj = self.store.get(m[1], {}).get(m[2])
            return httpx.Response(200, json=obj) if obj else httpx.Response(404)
        entity = path
        if entity not in self.store:
            return httpx.Response(404, json={"odata.error": {"message": {"value": "not found"}}})
        if request.method == "POST":
            body = json.loads(request.content)
            unknown = set(body) - set(ENTITIES[entity])
            if unknown:
                return httpx.Response(400, json={"odata.error": {"message": {"value": f"Неизвестные поля {unknown}"}}})
            ref = str(uuid.uuid4())
            self.counter += 1
            obj = {**body, "Ref_Key": ref, "DeletionMark": False}
            if entity.startswith("Document_"):
                obj["Number"] = f"0000-{self.counter:06d}"
            self.store[entity][ref] = obj
            self.posts.append((entity, body))
            return httpx.Response(201, json=obj)
        flt = request.url.params.get("$filter", "")
        rows = list(self.store[entity].values())
        fm = re.match(r"^(\w+) eq (?:'(.*)'|guid'(.*)') and DeletionMark eq false$", flt)
        if fm:
            field, val = fm[1], (fm[2] if fm[2] is not None else fm[3])
            rows = [r for r in rows if str(r.get(field)) == val.replace("''", "'")]
        skip = int(request.url.params.get("$skip", 0))
        top = int(request.url.params.get("$top", 0)) or len(rows)
        return httpx.Response(200, json={"value": rows[skip:skip + top]})

    def add(self, entity: str, **fields) -> str:
        ref = str(uuid.uuid4())
        self.store[entity][ref] = {**fields, "Ref_Key": ref, "DeletionMark": False}
        return ref
