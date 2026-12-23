"""Скиллы распознавания: app/skills/raspoznavanie-*/SKILL.md.

Скилл описывает один вид документа: по каким заголовкам его узнаёт алгоритм (titles), какой это
doc_type и что должен знать ИИ. Свои скиллы и правки кладутся в data/skills с тем же именем папки —
они важнее встроенных и не теряются при обновлении программы.
"""
import re
from difflib import SequenceMatcher
from pathlib import Path

from . import config

PREFIX = "raspoznavanie-"
COMMON = PREFIX + "obshchie-pravila"


def _parse(path: Path) -> dict:
    text = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
    m = re.match(r"---\n(.*?)\n---\n?(.*)", text, re.S)
    meta = {}
    for line in (m[1] if m else "").splitlines():
        if ":" in line and not line.startswith((" ", "#")):
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip().strip('"')
    return {"name": path.parent.name, "description": meta.get("description", ""),
            "doc_type": meta.get("doc_type", ""), "label": meta.get("label", ""),
            "titles": [norm(t) for t in meta.get("titles", "").split(";") if t.strip()],
            "body": (m[2] if m else text).strip()}


_cache: dict = {}


def load_all() -> dict[str, dict]:
    files: dict[str, Path] = {}
    for root in (config.SKILLS_DIR, config.DATA_DIR / "skills"):
        for f in sorted(root.glob(PREFIX + "*/SKILL.md")):
            files[f.parent.name] = f
    key = tuple((str(f), f.stat().st_mtime) for f in files.values())
    if _cache.get("key") != key:
        _cache.update(key=key, skills={n: _parse(f) for n, f in files.items()})
    return _cache["skills"]


_LOOK = str.maketrans("ABEKMHOPCTXY", "АВЕКМНОРСТХУ")


def norm(s: str) -> str:
    s = re.sub(r"№|\bN[OoEe°º]?(?=[\s.:\d]|$)", " № ", s)     # «№» часто читается как No или Ne
    s = s.upper().translate(_LOOK).replace("Ё", "Е")
    return re.sub(r"[^А-ЯӘҒҚҢӨҰҮҺІ0-9№]+", " ", s).strip()


def match_title(line: str) -> dict | None:
    """Скилл, чей заголовок стоит в начале строки. Терпит мелкие ошибки чтения."""
    n = norm(line)
    if len(n) < 3:
        return None
    best, score = None, 0.0
    for sk in load_all().values():
        for t in sk["titles"]:
            # перед заголовком бывает мусор от рамок и печатей: допускаем одно короткое слово
            for start in (n, n.split(" ", 1)[1] if " " in n and len(n.split(" ", 1)[0]) <= 2 else n):
                head = start[:len(t)]
                exact = start == t or start.startswith(t + " ")
                if exact:
                    r = 1.0 + len(t) / 1000      # из двух точных побеждает более длинный
                elif len(t) >= 10:
                    r = SequenceMatcher(None, head, t).ratio()
                    if r < 0.88:
                        continue
                else:
                    continue
                if r > score:
                    best, score = {"skill": sk["name"], "doc_type": sk["doc_type"], "label": sk["label"], "title": t}, r
    return best


def prompt_for(doc_type: str) -> str:
    """Текст для ИИ: общие правила + скилл вида. Вид неизвестен — короткие описания всех видов."""
    skills = load_all()
    parts = [skills[COMMON]["body"]] if COMMON in skills else []
    own = [s for s in skills.values() if s["doc_type"] == doc_type and s["name"] != COMMON]
    if doc_type and doc_type != "other" and own:
        parts += [s["body"] for s in own]
    else:
        parts.append("Виды документов:\n" + "\n".join(
            f"- {s['doc_type']}: {s['description']}" for s in skills.values() if s["doc_type"]))
    return "\n\n".join(parts)
