"""Выгрузка документов, проверенных бухгалтером, для дообучения модели.

    python -m tools.export_training ПАПКА

В папке появятся страницы документов (PNG) и dataset.jsonl: картинки, текст и правильный ответ.
Там реальные реквизиты и суммы: не выкладывайте папку в открытый доступ.
"""
import json
import sys
from pathlib import Path

from app import db, extract


def main(out: Path) -> int:
    db.init()
    out.mkdir(parents=True, exist_ok=True)
    with db.connect() as con:
        ids = [r[0] for r in con.execute("SELECT doc_id FROM lessons ORDER BY doc_id")]
    n = 0
    with open(out / "dataset.jsonl", "w", encoding="utf-8") as f:
        for i in ids:
            d = db.get_document(i)
            if not d or not d["file_path"] or not Path(d["file_path"]).exists():
                continue
            _, images = extract.extract(d["file_path"])
            names = []
            for k, png in enumerate(images, 1):
                names.append(f"{i}_{k}.png")
                (out / names[-1]).write_bytes(png)
            answer = {k: v for k, v in d["data"].items() if not k.startswith("_")}
            f.write(json.dumps({"id": i, "kind": d["kind"], "images": names, "text": d["text"], "answer": answer},
                               ensure_ascii=False) + "\n")
            n += 1
    return n


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    print("Выгружено документов:", main(Path(sys.argv[1])))
