"""Пачки сканов: много файлов или один большой PDF → отдельные документы.

Работу делит граница: страницы читает и режет алгоритм (быстро), а ИИ отвечает на короткий вопрос
только по тем страницам, где алгоритм не уверен.
"""
import re
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from uuid import uuid4

from . import config, db, doc_skills, fields, llm, ocr
from .extract import IMAGE_EXT, MIN_TEXT

THREADS = 4
HEAD_PART = 0.6      # заголовок документа ищем в верхней части страницы
MAX_BATCH_PAGES = 3000


def page_info(text: str, conf: float = 100, rotate: int = 0, blank: bool = False) -> dict:
    """Приметы страницы: вид, номер, дата, «страница N из M», БИНы."""
    lines = [x for x in text.splitlines() if x.strip()]
    head = lines[:max(20, int(len(lines) * HEAD_PART))]
    titles = []
    for i, line in enumerate(lines):
        hit = doc_skills.match_title(line)
        # «Договор № 5» внутри счёта — это поле, а не заголовок: чужие виды узнаём только в самом верху
        if hit and hit["doc_type"] == "other" and (i > 4 or len(line.split()) > 9):
            hit = None
        if hit:
            # номер и дата бывают на следующей строке
            h = fields.header(line)
            nxt = fields.header(lines[i + 1]) if i + 1 < len(lines) else {"number": "", "date": ""}
            titles.append({**hit, "number": h["number"] or nxt["number"], "date": h["date"] or nxt["date"],
                           "line": line, "in_head": i < len(head)})
    tops = [t for t in titles if t["in_head"]]
    title = next((t for t in tops if t["doc_type"] != "other"), tops[0] if tops else None)
    m = re.search(r"(?:стр(?:аница|\.)?|лист|бет)\s*№?\s*(\d{1,3})\s*(?:из|/|of)\s*(\d{1,3})", text, re.I)
    page_no, page_of = (int(m[1]), int(m[2])) if m and 0 < int(m[1]) <= int(m[2]) else (0, 0)
    second = [t for t in titles if title and t is not title and t["doc_type"] == title["doc_type"]
              and t["number"] and title["number"] and t["number"] != title["number"]]
    return {"text": text, "conf": conf, "rotate": rotate, "blank": blank, "title": title,
            "page_no": page_no, "page_of": page_of, "bins": [b["value"] for b in fields.bins(text)],
            "two_docs": bool(second)}


def decide(page: dict, cur: dict | None) -> tuple[str, str]:
    """new / same / blank / unsure — и почему. cur — документ, который сейчас собираем."""
    if page["blank"]:
        return "blank", "пустая страница"
    if page["page_no"] > 1 and cur:
        return "same", f"страница {page['page_no']} из {page['page_of']}"
    t = page["title"]
    if t:
        c = cur and cur["title"]
        if c and c["doc_type"] == t["doc_type"] and t["number"] and t["number"] == c["number"]:
            return "same", "повтор заголовка того же документа"
        return "new", f"заголовок «{t['label']}»"
    if not cur:
        return "unsure", "первая страница без заголовка"
    if page["page_no"] == 1:
        return "new", "страница 1"
    if len(page["text"]) < MIN_TEXT:
        return "unsure", "мало текста"
    if page["bins"] and cur["bins"] and not set(page["bins"]) & set(cur["bins"]):
        return "unsure", "другие БИН, а заголовка нет"
    if cur["done"]:
        return "unsure", "предыдущий документ закончился"
    return "same", "продолжение без заголовка"


def split(pages: list[dict], ask=None) -> list[dict]:
    """Делит страницы на документы. ask(page_index) → {"first_page", "doc_type"} или None — вопрос к ИИ."""
    docs: list[dict] = []
    cur = None
    for i, p in enumerate(pages):
        verdict, why = decide(p, cur)
        note, doc_type = "", (p["title"] or {}).get("doc_type", "")
        if verdict == "unsure":
            a = ask(i) if ask else None
            if a:
                verdict = "new" if a.get("first_page") or not cur else "same"
                doc_type = a.get("doc_type") or ""
                why = f"{config.AI_NAME}: " + ("новый документ" if verdict == "new" else "продолжение")
            else:
                verdict = "new"
                note = f"Граница документа определена неуверенно ({why})"
        if verdict == "blank":
            continue
        if verdict == "new":
            cur = {"pages": [], "title": p["title"], "bins": [], "doc_type": doc_type, "why": why,
                   "notes": [], "done": False}
            docs.append(cur)
        cur["pages"].append(i)
        cur["bins"] += [b for b in p["bins"] if b not in cur["bins"]]
        if p["page_of"] and p["page_no"] == p["page_of"]:
            cur["done"] = True
        if note:
            cur["notes"].append(note)
        if p["two_docs"]:
            cur["notes"].append("На одной странице похоже на два документа — разделите скан")
    return docs


# ---------- файлы ----------

def _read_pdf(path: Path, progress) -> list[dict]:
    from pypdf import PdfReader
    reader = PdfReader(str(path))
    n = len(reader.pages)
    if n > MAX_BATCH_PAGES:
        raise db.UserError(f"В файле {n} страниц — разделите его, предел {MAX_BATCH_PAGES}")
    pdf = ocr.open_pdf(path)

    def one(i: int) -> dict:
        try:
            text = (reader.pages[i].extract_text() or "").strip()
        except Exception:
            text = ""
        if len(text) >= MIN_TEXT:
            info = page_info(text)
            info["digital"] = True
        else:
            r = ocr.read_image(ocr.render(pdf, i))
            # страница с парой строк почти белая, но если в файле есть текст, она не пустая
            info = page_info(r["text"] or text, r["conf"], r["rotate"], r["blank"] and not text)
            info["digital"] = False
        progress()
        return info
    try:
        with ThreadPoolExecutor(THREADS) as ex:
            return list(ex.map(one, range(n)))
    finally:
        with ocr._pdf_lock:
            pdf.close()


def _ask_ai(path: Path, pages: list[dict]):
    def ask(i: int) -> dict | None:
        pdf = ocr.open_pdf(path)
        try:
            img = ocr.render(pdf, i, 110)
        finally:
            with ocr._pdf_lock:
                pdf.close()
        if pages[i]["rotate"]:
            img = img.rotate(-pages[i]["rotate"], expand=True)
        buf = BytesIO()
        img.convert("RGB").save(buf, format="PNG")
        try:
            return llm.classify_page(buf.getvalue())
        except llm.AIError:
            return None  # ИИ недоступен — граница останется «неуверенной», документ станет жёлтым
    return ask


def _images_to_pdf(paths: list[Path], out: Path) -> None:
    """Фото и многостраничные TIFF → один PDF."""
    from PIL import Image, ImageOps, ImageSequence
    frames = []
    for p in paths:
        with Image.open(p) as im:
            for fr in ImageSequence.Iterator(im):
                f = ImageOps.exif_transpose(fr.copy()).convert("RGB")
                f.thumbnail((ocr.MAX_SIDE, ocr.MAX_SIDE))
                frames.append(f)
    # разрешение подбираем так, чтобы страница получилась размером с A4
    res = max(72, max(max(f.size) for f in frames) / 11.7)
    frames[0].save(out, format="PDF", save_all=True, append_images=frames[1:], resolution=res)


def _write_part(src: Path, pages: list[dict], idx: list[int], out: Path) -> None:
    from pypdf import PdfReader, PdfWriter
    reader, w = PdfReader(str(src)), PdfWriter()
    for i in idx:
        page = w.add_page(reader.pages[i])
        if pages[i]["rotate"]:
            page.rotate(pages[i]["rotate"])
    with open(out, "wb") as f:
        w.write(f)


def _natural(name: str) -> list:
    return [int(x) if x.isdigit() else x.lower() for x in re.split(r"(\d+)", name)]


def process(b: dict) -> None:
    """Режет пачку. Документы создаются в конце одним разом, поэтому прерванную пачку можно начать заново."""
    bid = b["id"]
    done = [0]
    lock = db._lock
    try:
        found, errors, blanks = [], [], []
        for f in sorted(b["files"], key=lambda x: _natural(x["name"])):
            path, name = Path(f["path"]), f["name"]
            ext = path.suffix.lower()

            def progress():
                with lock:
                    done[0] += 1
                    if done[0] % 3 == 0 or done[0] < 4:
                        db.update_batch(bid, pages_done=done[0])
            try:
                if ext in IMAGE_EXT:
                    pdf_path = path.with_suffix(".scan.pdf")
                    _images_to_pdf([path], pdf_path)
                    path = pdf_path
                elif ext != ".pdf":      # Excel, Word, письма: один файл — один документ
                    found.append({"file_name": name, "file_path": str(path), "ocr": None})
                    progress()
                    continue
                pages = _read_pdf(path, progress)
                empty = [str(i + 1) for i, p in enumerate(pages) if p["blank"]]
                if empty:
                    blanks.append(f"{name}: стр. {', '.join(empty)}")
                for d in split(pages, _ask_ai(path, pages)):
                    idx = d["pages"]
                    if len(idx) == len(pages) and not any(p["rotate"] for p in pages):
                        part, label = path, name
                    else:
                        folder = config.FILES_DIR / uuid4().hex[:12]
                        folder.mkdir(parents=True)
                        span = str(idx[0] + 1) if len(idx) == 1 else f"{idx[0] + 1}-{idx[-1] + 1}"
                        label = f"{Path(name).stem}, стр. {span}.pdf"
                        part = folder / f"p{span}.pdf"
                        _write_part(path, pages, idx, part)
                    scans = [pages[i] for i in idx if not pages[i]["digital"]]
                    meta = {"pages": [i + 1 for i in idx], "doc_type": d["doc_type"], "why": d["why"],
                            "notes": d["notes"], "digital": not scans,
                            "title_line": (d["title"] or {}).get("line", ""),
                            "conf": min((p["conf"] for p in scans), default=100),
                            "text": "\n\n".join(pages[i]["text"] for i in idx)}
                    found.append({"file_name": label, "file_path": str(part), "ocr": meta})
            except Exception as e:   # битый файл не должен останавливать остальную пачку
                errors.append(f"{name}: {e}")
                found.append({"file_name": name, "file_path": str(path), "ocr": None, "status": "error",
                              "error": f"Файл не прочитан: {e}"[:500], "light": "red"})
        db.finish_batch(bid, found, b["created_by"], pages_done=done[0], error="; ".join(errors)[:1000])
        db.log(None, "Пачка разобрана", f"{b['name']}: страниц {done[0]}, документов {len(found)}"
               + (f". Пустые страницы пропущены: {'; '.join(blanks)}"[:1500] if blanks else ""), b["created_by"])
    except Exception as e:
        db.update_batch(bid, status="error", error=str(e)[:1000])
        db.log(None, "Ошибка разбора пачки", f"{b['name']}: {e}")


def add(files: list[dict], who: str, name: str = "") -> int:
    """files: [{name, path}]."""
    name = name or (files[0]["name"] if len(files) == 1 else f"{len(files)} файлов")
    return db.create_batch(name, files, who, _count_pages(files))


def _count_pages(files: list[dict]) -> int:
    from pypdf import PdfReader
    n = 0
    for f in files:
        try:
            n += len(PdfReader(f["path"]).pages) if f["path"].lower().endswith(".pdf") else 1
        except Exception:
            n += 1
    return n
