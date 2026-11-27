"""Начальные настройки BuhFlow для тестовой базы 1С «Тест_BuhFlow» (ТОО «Альфа Трейд»).

    python -m tools.demo_setup

Заполняет реквизиты компании и включает подключение к 1С через обработку
«Подключение BuhFlow». Уже заданные настройки не перезаписывает.
"""
from app import db


def main() -> None:
    db.init()
    company = db.get_setting("company")
    if not company.get("bin"):
        db.set_setting("company", {
            **company, "name": 'ТОО "Альфа Трейд"', "bin": "190540012345",
            "iik": "KZ86125KZT5004100100", "bik": "HSBKKZKX", "bank": 'АО "Народный Банк Казахстана"',
            "kbe": "17", "address": "г. Алматы, пр. Абая, 150", "phone": "+7 727 300 00 00",
            "director": "Иванов А.А.", "accountant": "Сериккызы А.", "vat_payer": True})
        print("Компания: ТОО «Альфа Трейд» (тест)")
    onec = db.get_setting("onec")
    if not onec.get("configured_demo"):
        db.set_setting("onec", {**onec, "enabled": True, "mode": "bridge", "sync_minutes": 1,
                                "configured_demo": True})
        print("1С: подключение через обработку «Подключение BuhFlow»")
    ai = db.get_setting("ai")
    if not ai.get("configured_demo"):
        db.set_setting("ai", {**ai, "model": "qwen2.5:7b", "vision_model": "qwen2.5vl:3b",
                              "timeout": 900, "configured_demo": True})
        print("ИИ: Ollama, qwen2.5:7b")


if __name__ == "__main__":
    main()
