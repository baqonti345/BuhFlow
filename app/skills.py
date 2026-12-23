"""Скиллы Oper AI: справочники в app/skills/<имя>/SKILL.md.

Файл начинается с блока --- name, description, triggers, sources, checked, valid_until ---, дальше Markdown.
Локальная модель держит мало текста, поэтому в подсказку идут не файлы целиком, а только разделы «##»,
подходящие к вопросу. Здесь подбираются законы (папки zakon-*); скиллы распознавания читает app/doc_skills.py.
"""
import datetime as dt
import functools
import re

from . import config

SKILLS_DIR = config.resource_dir() / "app" / "skills"
MAX_CHARS = 5000
MAX_SECTIONS = 4

_WORD = re.compile(r"[a-zа-я0-9]+(?:[.-][a-zа-я0-9]+)*")
_STOP = set("и в во на с со по к ко у о об от до за из для при не ни но а или ли же бы что как это то так все мне мы "
            "я он она они нам наш ваш его ее их если когда где кто чем чего какой какая какие какого сколько надо "
            "нужно можно есть быть будет был была год года году годы".split())


_ENDING = re.compile(r"(?:ами|ями|ого|его|ому|ему|ыми|ими|ой|ей|ый|ий|ая|яя|ое|ее|ые|ие|ых|их|ую|юю|ом|ем|ов|ев|ам|ям|"
                     r"ах|ях|а|я|о|е|ы|и|у|ю|ь)$")


def _stem(word: str) -> str:
    # грубая основа: без окончания, не длиннее 7 букв («проводка» и «проводкой» совпадут, «проводить» нет)
    if word[0].isdigit() or len(word) < 4:
        return word
    base = _ENDING.sub("", word)
    return (base if len(base) >= 3 else word)[:7]


def _stems(text: str) -> list[str]:
    return [_stem(w) for w in _WORD.findall(text.lower().replace("ё", "е")) if w not in _STOP]


def parse(text: str) -> tuple[dict, str]:
    """Возвращает (поля из блока ---, текст)."""
    m = re.match(r"---\r?\n(.*?)\r?\n---\r?\n(.*)", text, re.S)
    if not m:
        return {}, text
    meta = {}
    for line in m.group(1).splitlines():
        key, sep, value = line.partition(":")
        if sep:
            meta[key.strip()] = value.strip()
    return meta, m.group(2).strip()


def load(name: str) -> str:
    """Текст скилла целиком, без служебного блока."""
    if not re.fullmatch(r"[a-z0-9-]+", name):
        raise ValueError(f"Недопустимое имя скилла: {name}")
    return parse((SKILLS_DIR / name / "SKILL.md").read_text(encoding="utf-8"))[1]


@functools.lru_cache(maxsize=1)
def _laws() -> list[dict]:
    out = []
    for path in sorted(SKILLS_DIR.glob("zakon-*/SKILL.md")):
        meta, body = parse(path.read_text(encoding="utf-8"))
        chunks = re.split(r"^## ", body, flags=re.M)[1:]
        out.append({
            "name": path.parent.name,
            "triggers": [t for t in (_stems(x) for x in meta.get("triggers", "").split(",")) if t],
            "sources": [x.strip() for x in meta.get("sources", "").split(",") if x.strip()],
            "checked": meta.get("checked", ""), "valid_until": meta.get("valid_until", ""),
            "sections": [{"title": c.split("\n", 1)[0].strip(), "text": "## " + c.strip(),
                          "head": set(_stems(c.split("\n", 1)[0])), "stems": set(_stems(c))} for c in chunks],
        })
    return out


def select(question: str, max_chars: int = MAX_CHARS) -> list[dict]:
    """Разделы законов под вопрос, самые подходящие первыми. Пусто — вопрос не о законах."""
    words = set(_stems(question))
    found = []
    for skill in _laws():
        hits = sum(1 for t in skill["triggers"] if set(t) <= words)
        if not hits:
            continue
        for order, s in enumerate(skill["sections"]):
            score = 3 * len(words & s["head"]) + len(words & s["stems"]) + min(hits, 3)
            found.append((-score, order, skill, s))
    found.sort(key=lambda x: (x[0], x[1], x[2]["name"]))
    out, used = [], 0
    for _, _, skill, s in found[:MAX_SECTIONS * 2]:
        if len(out) == MAX_SECTIONS:
            break
        if out and used + len(s["text"]) > max_chars:
            continue
        used += len(s["text"])
        out.append({"skill": skill["name"], "title": s["title"], "text": s["text"], "sources": skill["sources"],
                    "checked": skill["checked"], "valid_until": skill["valid_until"]})
    return out


def select_for_chat(messages: list[str]) -> list[dict]:
    """По последнему вопросу, а для уточнений («а в 2027?») — вместе с предыдущим."""
    if not messages:
        return []
    found = select(messages[-1])
    if not found and len(messages) > 1 and len(messages[-1]) <= 60 and re.match(r"\s*(а|и)\s", messages[-1], re.I):
        found = select(messages[-2] + " " + messages[-1])
    return found


def _ru_date(iso: str) -> str:
    return ".".join(reversed(iso.split("-")))


def _outdated(sections: list[dict], today: dt.date) -> bool:
    return any(s["valid_until"] and today.isoformat() > s["valid_until"] for s in sections)


def prompt(sections: list[dict], today: dt.date | None = None) -> str:
    """Блок для подсказки модели."""
    if not sections:
        return ""
    today = today or dt.date.today()
    head = (f"Сегодня {today:%d.%m.%Y}. Вопрос о законодательстве Казахстана. Отвечай только по нормам ниже, "
            "называй статью и год, к которому относится цифра. Если ответа в нормах нет, так и скажи и посоветуй "
            "проверить на adilet.zan.kz. Не добавляй ставки, сроки и статьи по памяти.")
    if _outdated(sections, today):
        head += " Предупреди: показатели в справочнике могли устареть, их надо сверить."
    return head + "\n\n" + "\n\n".join(s["text"] for s in sections)


def footer(sections: list[dict], today: dt.date | None = None) -> str:
    """Подпись с источниками: её ставит программа, а не модель, поэтому ссылки всегда верные."""
    if not sections:
        return ""
    sources = list(dict.fromkeys(x for s in sections for x in s["sources"]))[:3]
    checked = min(s["checked"] for s in sections)
    text = f"Источник: {', '.join(sources)} (справочник сверен {_ru_date(checked)})."
    if _outdated(sections, today or dt.date.today()):
        text += " Справочник мог устареть, сверьте цифры."
    return text
