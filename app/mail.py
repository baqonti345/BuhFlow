"""Почта: приём документов из ящика (IMAP) и отправка писем (SMTP).

• Каждое вложение письма становится документом в очереди.
• Письмо без вложений (например, «выставьте счёт») — тоже документ, разбирается его текст.
• Если не хватает данных, отправителю уходит письмо-уточнение. Ответ на него
  автоматически привязывается к тому же документу, и документ распознаётся заново.
"""
import email
import imaplib
import re
import smtplib
import ssl
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.utils import make_msgid, parseaddr
from pathlib import Path

from . import config, db, extract
from .schema import FIELD_NAMES


class MailError(Exception):
    pass


def _dec(value) -> str:
    try:
        return str(make_header(decode_header(value or "")))
    except Exception:
        return value or ""


def _body_text(msg) -> str:
    plain, html = [], []
    for part in msg.walk():
        if part.get_content_maintype() == "multipart" or part.get_filename():
            continue
        try:
            payload = part.get_payload(decode=True)
            if payload is None:
                continue
            text = payload.decode(part.get_content_charset() or "utf-8", errors="ignore")
        except Exception:
            continue
        if part.get_content_type() == "text/plain":
            plain.append(text)
        elif part.get_content_type() == "text/html":
            html.append(extract._html(text))
    text = "\n".join(plain) or "\n".join(html)
    # отрезаем цитату предыдущих писем
    text = re.split(r"\n(?:>|-{2,} ?Original|-----Исходное|От: .*\n.*Отправлено)", text)[0]
    return text.strip()[:10000]


def _safe_name(name: str) -> str:
    name = re.sub(r"[^\w.\- ]", "_", name).strip() or "file"
    return name[-120:]


def save_file(content: bytes, name: str) -> Path:
    from uuid import uuid4
    folder = config.FILES_DIR / uuid4().hex[:12]
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / _safe_name(name)
    path.write_bytes(content)
    return path


def _sender_allowed(sender: str) -> bool:
    allowed = [a.strip().lower() for a in (db.get_setting("mail").get("allowed_senders") or "").split(",") if a.strip()]
    if not allowed:
        return True
    sender = sender.lower()
    return any(sender == a or sender.endswith("@" + a.lstrip("@")) for a in allowed)


def handle_message(raw: bytes) -> list[int]:
    """Разбирает одно письмо. Возвращает id созданных/обновлённых документов."""
    msg = email.message_from_bytes(raw)
    sender = parseaddr(msg.get("From", ""))[1]
    subject = _dec(msg.get("Subject", ""))
    message_id = (msg.get("Message-ID") or "").strip()
    if not _sender_allowed(sender):
        db.log(None, "Письмо пропущено", f"Отправитель {sender} не в списке разрешённых")
        return []
    body = _body_text(msg)
    attachments = []
    for part in msg.walk():
        fname = part.get_filename()
        if fname:
            fname = _dec(fname)
            if Path(fname).suffix.lower() in extract.SUPPORTED:
                attachments.append((fname, part.get_payload(decode=True) or b"", part.get_content_type()))

    # ответ на наше уточнение?
    refs = re.findall(r"<[^>]+>", (msg.get("In-Reply-To") or "") + " " + (msg.get("References") or ""))
    doc_id = db.doc_by_sent(refs)
    if doc_id:
        doc = db.get_document(doc_id)
        extra = (doc.get("extra_text") or "") + f"\n\n--- Ответ на уточнение от {sender}:\n{body}"
        fields = {"extra_text": extra, "status": "new"}
        data = doc.get("data") or {}
        data["_edited"] = True  # уже найденные поля сохраняем, ответ только дополняет
        fields["data"] = data
        if attachments and not doc.get("file_path"):
            name, content, mime = attachments[0]
            fields.update(file_name=name, file_path=str(save_file(content, name)), mime=mime)
        db.update_document(doc_id, **fields)
        db.log(doc_id, "Получен ответ на уточнение", f"От {sender}")
        return [doc_id]

    ids = []
    if attachments:
        for name, content, mime in attachments:
            path = save_file(content, name)
            ids.append(db.create_document(source="email", sender=sender, subject=subject,
                                          message_id=message_id, file_name=name, file_path=str(path),
                                          mime=mime, extra_text=f"Тема: {subject}\n{body}"))
    elif body:
        ids.append(db.create_document(source="email", sender=sender, subject=subject,
                                      message_id=message_id, text=f"Тема: {subject}\n{body}"))
    for i in ids:
        db.log(i, "Получен по почте", f"От {sender}: {subject}")
    return ids


def poll() -> int:
    """Забирает новые письма из ящика. Возвращает число обработанных писем."""
    cfg = db.get_setting("mail")
    if not cfg.get("enabled") or not cfg.get("imap_host"):
        return 0
    try:
        imap = imaplib.IMAP4_SSL(cfg["imap_host"], int(cfg.get("imap_port") or 993))
        imap.login(cfg["imap_user"], cfg["imap_password"])
    except Exception as e:
        raise MailError(f"Не удалось войти в почтовый ящик: {e}")
    n = 0
    try:
        imap.select(cfg.get("imap_folder") or "INBOX")
        typ, data = imap.search(None, "UNSEEN")
        for num in (data[0].split() if data and data[0] else [])[:50]:
            typ, parts = imap.fetch(num, "(RFC822)")  # письмо помечается прочитанным
            if parts and isinstance(parts[0], tuple):
                try:
                    handle_message(parts[0][1])
                except Exception as e:
                    db.log(None, "Ошибка разбора письма", str(e))
                n += 1
    finally:
        try:
            imap.logout()
        except Exception:
            pass
    return n


def send(to: str, subject: str, body: str, doc_id: int | None = None, in_reply_to: str = "",
         attachments: list[tuple[str, bytes, str]] | None = None) -> str:
    cfg = db.get_setting("mail")
    if not cfg.get("smtp_host"):
        raise MailError("Не настроена отправка почты (Настройки → Почта)")
    msg = EmailMessage()
    sender = cfg.get("smtp_user") or cfg.get("imap_user")
    msg["From"] = f"{cfg.get('from_name') or ''} <{sender}>"
    msg["To"] = to
    msg["Subject"] = subject
    mid = make_msgid(domain=(sender.split("@")[-1] if "@" in sender else None))
    msg["Message-ID"] = mid
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = in_reply_to
    msg.set_content(body)
    for name, content, mime in attachments or []:
        maintype, _, subtype = mime.partition("/")
        msg.add_attachment(content, maintype=maintype, subtype=subtype or "octet-stream", filename=name)
    port = int(cfg.get("smtp_port") or 465)
    try:
        if port == 465:
            smtp = smtplib.SMTP_SSL(cfg["smtp_host"], port, context=ssl.create_default_context(), timeout=30)
        else:
            smtp = smtplib.SMTP(cfg["smtp_host"], port, timeout=30)
            smtp.starttls(context=ssl.create_default_context())
        smtp.login(cfg.get("smtp_user") or cfg["imap_user"], cfg.get("smtp_password") or cfg["imap_password"])
        smtp.send_message(msg)
        smtp.quit()
    except Exception as e:
        raise MailError(f"Не удалось отправить письмо: {e}")
    if doc_id:
        db.remember_sent(mid, doc_id)
    return mid


def draft_clarification(doc: dict, missing: list[str]) -> dict:
    company = db.get_setting("company")
    items = "\n".join(f"  • {FIELD_NAMES.get(m, m)}" for m in missing)
    what = doc.get("file_name") or doc.get("subject") or "ваш документ"
    body = (f"Здравствуйте!\n\nСпасибо, мы получили {what}.\n"
            f"Чтобы провести его, не хватает следующих данных:\n{items}\n\n"
            "Пожалуйста, ответьте на это письмо и укажите их (или пришлите документ, где они есть).\n\n"
            f"С уважением,\n{company.get('name') or 'Бухгалтерия'}")
    subj = doc.get("subject") or "Уточнение по документу"
    return {"to": doc.get("sender") or "", "subject": subj if subj.lower().startswith("re:") else f"Re: {subj}",
            "body": body}


def send_clarification(doc_id: int, missing: list[str], text: dict | None = None, who: str = "система") -> None:
    doc = db.get_document(doc_id)
    draft = text or draft_clarification(doc, missing)
    if not draft.get("to"):
        raise MailError("У документа нет адреса отправителя")
    send(draft["to"], draft["subject"], draft["body"], doc_id=doc_id, in_reply_to=doc.get("message_id") or "")
    db.log(doc_id, "Отправлено уточнение", f"Кому: {draft['to']}\n{draft['body']}", who)


def test_connection() -> dict:
    cfg = db.get_setting("mail")
    msgs = []
    ok = True
    if cfg.get("imap_host"):
        try:
            imap = imaplib.IMAP4_SSL(cfg["imap_host"], int(cfg.get("imap_port") or 993))
            imap.login(cfg["imap_user"], cfg["imap_password"])
            imap.select(cfg.get("imap_folder") or "INBOX")
            imap.logout()
            msgs.append("Входящая почта (IMAP): связь есть")
        except Exception as e:
            ok = False
            msgs.append(f"IMAP: ошибка — {e}")
    if cfg.get("smtp_host"):
        try:
            port = int(cfg.get("smtp_port") or 465)
            smtp = (smtplib.SMTP_SSL(cfg["smtp_host"], port, timeout=20) if port == 465
                    else smtplib.SMTP(cfg["smtp_host"], port, timeout=20))
            if port != 465:
                smtp.starttls()
            smtp.login(cfg.get("smtp_user") or cfg["imap_user"], cfg.get("smtp_password") or cfg["imap_password"])
            smtp.quit()
            msgs.append("Исходящая почта (SMTP): связь есть")
        except Exception as e:
            ok = False
            msgs.append(f"SMTP: ошибка — {e}")
    if not msgs:
        return {"ok": False, "message": "Почта не настроена"}
    return {"ok": ok, "message": "\n".join(msgs)}
