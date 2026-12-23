"""Достаёт из файла текст или картинки страниц для ИИ."""
from io import BytesIO
from pathlib import Path

MAX_PAGES = 4          # столько страниц скана показываем ИИ; текст читаем со всех
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}
MIN_TEXT = 80          # меньше символов на странице — считаем, что это скан

SUPPORTED = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff",
             ".xlsx", ".xlsm", ".docx", ".txt", ".csv", ".html", ".htm", ".eml"}


def extract(path: str | Path) -> tuple[str, list[bytes]]:
    """Возвращает (текст, картинки PNG). Если текст есть — картинки не нужны."""
    p = Path(path)
    ext = p.suffix.lower()
    if ext == ".pdf":
        return _pdf(p)
    if ext in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"):
        return "", [_to_png(p.read_bytes())]
    if ext in (".xlsx", ".xlsm"):
        return _xlsx(p), []
    if ext == ".docx":
        return _docx(p), []
    if ext in (".html", ".htm"):
        return _html(p.read_text(encoding="utf-8", errors="ignore")), []
    return p.read_text(encoding="utf-8", errors="ignore"), []


def read(path: str | Path, meta: dict | None = None) -> dict:
    """Всё, что нужно для распознавания: {text, images, digital, conf, notes, doc_type, title_line}.

    meta — то, что уже прочитано при разборе пачки, чтобы не читать скан второй раз."""
    from . import batch, config, ocr

    p = Path(path)
    out = {"text": "", "images": [], "digital": True, "conf": 100, "notes": [], "doc_type": "", "title_line": ""}
    text, images = extract(p)
    out["images"] = images
    if meta and meta.get("text") is not None:
        out.update({k: meta[k] for k in ("text", "digital", "conf", "doc_type", "title_line") if k in meta})
        out["notes"] = list(meta.get("notes") or [])
    elif not images:
        out["text"] = text
    else:
        out["digital"] = False
        parts, confs = [text] if text else [], []
        for img in _ocr_images(p):
            r = ocr.read_image(img)
            parts.append(r["text"])
            if not r["blank"]:
                confs.append(r["conf"])
        out["text"] = "\n\n".join(x for x in parts if x)
        out["conf"] = min(confs, default=0)
    if not out["title_line"] and out["text"]:
        t = batch.page_info(out["text"])["title"]
        if t:
            out["title_line"], out["doc_type"] = t["line"], t["doc_type"]
    total = page_count(p)
    if images and total > MAX_PAGES:
        out["notes"].append(f"{config.AI_NAME} видел первые {MAX_PAGES} страниц из {total} — проверьте остальные")
    return out


def page_count(p: Path) -> int:
    if p.suffix.lower() != ".pdf":
        return 1
    from pypdf import PdfReader
    return len(PdfReader(str(p)).pages)


def _ocr_images(p: Path):
    from . import ocr
    if p.suffix.lower() == ".pdf":
        pdf = ocr.open_pdf(p)
        for i in range(len(pdf)):
            yield ocr.render(pdf, i)
    else:
        from PIL import Image, ImageOps
        yield ImageOps.exif_transpose(Image.open(p))


def _pdf(p: Path) -> tuple[str, list[bytes]]:
    from pypdf import PdfReader

    reader = PdfReader(str(p))
    pages = reader.pages
    texts = []
    for page in pages:
        try:
            texts.append(page.extract_text() or "")
        except Exception:
            texts.append("")
    text = "\n\n".join(t.strip() for t in texts if t.strip())
    if len(text) >= MIN_TEXT * len(pages):
        return text, []
    # скан: рендерим страницы в картинки
    from . import ocr

    pdf = ocr.open_pdf(p)
    images = [_pil_png(ocr.render(pdf, i, 150)) for i in range(min(len(pdf), MAX_PAGES))]   # 150 dpi хватает для мелкого шрифта
    return text, images


def _pil_png(img) -> bytes:
    img = img.convert("RGB")
    img.thumbnail((1800, 1800))
    buf = BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _to_png(data: bytes) -> bytes:
    from PIL import Image, ImageOps

    img = Image.open(BytesIO(data))
    img = ImageOps.exif_transpose(img)  # фото с телефона бывают повёрнуты
    return _pil_png(img)


def _xlsx(p: Path) -> str:
    from openpyxl import load_workbook

    wb = load_workbook(p, data_only=True, read_only=True)
    out = []
    for ws in wb.worksheets[:3]:
        out.append(f"## Лист {ws.title}")
        for row in ws.iter_rows(values_only=True, max_row=300):
            cells = [str(c).strip() for c in row if c not in (None, "")]
            if cells:
                out.append(" | ".join(cells))
    return "\n".join(out)


def _docx(p: Path) -> str:
    import docx

    d = docx.Document(str(p))
    out = [para.text for para in d.paragraphs if para.text.strip()]
    for table in d.tables:
        for row in table.rows:
            out.append(" | ".join(c.text.strip() for c in row.cells))
    return "\n".join(out)


def _html(html: str) -> str:
    import re
    from html import unescape

    html = re.sub(r"(?is)<(script|style).*?</\1>", " ", html)
    html = re.sub(r"(?i)<br\s*/?>|</p>|</tr>|</div>", "\n", html)
    html = re.sub(r"(?i)</td>|</th>", " | ", html)
    text = unescape(re.sub(r"<[^>]+>", " ", html))
    return re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n", text)).strip()
