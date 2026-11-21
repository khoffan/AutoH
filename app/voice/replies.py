"""What AutoH says out loud (v2.2.1). Pure functions: results -> one short sentence.

The toast text (controller._summary) has ✓ / ✗ / emoji and one line per command;
spoken replies are a single short polite sentence without symbols. Numbers and
"%" are left as digits: the TTS normalizer reads "30%" as "สามสิบเปอร์เซ็นต์".
English app names are respelled for the voice in speaker.respell(), not here.
"""
from __future__ import annotations

import re

MAX_SPOKEN_OPTIONS = 3
NOT_UNDERSTOOD = "ไม่เข้าใจคำสั่งค่ะ"
_NUMBER_WORDS = ("หนึ่ง", "สอง", "สาม", "สี่", "ห้า")
_THAI = re.compile(r"[฀-๿]")
# Keep letters, digits, Thai, spaces and a few readable marks; drop emoji, ✓ ✗ – " ( ) etc.
_UNSPOKEN = re.compile(r"[^\w฀-๿\s%.,+\-]")
_RESULT_LEVEL = re.compile(r"^(volume|brightness) (\d+)%$")
_LEVEL_WORDS = {"volume": "เสียง", "brightness": "ความสว่าง"}
# Labels are written for the screen; spoken, the kind of target is obvious.
_SHORTER = (("เปิดโปรแกรม ", "เปิด "), ("ปิดโปรแกรม ", "ปิด "), ("เปิดเว็บ ", "เปิด "))


def clean(text: str) -> str:
    """Remove symbols and "(asides)" the voice should not read; collapse spaces."""
    text = re.sub(r"\([^)]*\)", " ", text or "")   # "พักเครื่อง (sleep)", "(2 windows)"
    text = _UNSPOKEN.sub(" ", text)
    text = re.sub(r"\s+-\s+|^\s*-\s*|\s*-\s*$", " ", text)   # dashes used as separators
    return re.sub(r"\s+", " ", text).strip()


def join(first: str, second: str) -> str:
    """Thai runs on without a space; after a Latin word or a number keep one."""
    if not first:
        return second
    return first + second if _THAI.match(first[-1]) else f"{first} {second}"


def polite(text: str) -> str:
    """End every reply with ค่ะ / คะ."""
    text = text.strip()
    if not text or text.endswith(("ค่ะ", "คะ")):
        return text
    return join(text, "ค่ะ")


def spoken_label(label: str) -> str:
    text = clean(label)
    for long, short in _SHORTER:
        if text.startswith(long):
            return short + text[len(long):]
    return text


def confirm_text(question: str) -> str:
    """"เปิดโปรแกรม Notepad ใช่ไหม?" -> "เปิด Notepad ใช่ไหมคะ"."""
    text = spoken_label(question)
    if text.endswith("ใช่ไหม"):
        return text + "คะ"
    return text


def pick_text(heard: str, options: list[tuple]) -> str:
    """"หมายถึงอันไหนคะ หนึ่ง OneNote สอง Notepad" — at most the first 3 choices.

    options: [(kind, name, score)] as in ask_pick / picker_options.
    """
    parts = ["หมายถึงอันไหนคะ"]
    for word, (kind, name, *_rest) in zip(_NUMBER_WORDS, options[:MAX_SPOKEN_OPTIONS]):
        if kind == "web_search":
            name = "ค้นหาใน Google"
        elif kind == "play_music":
            name = "เล่นบน YouTube"
        parts.append(f"{word} {clean(name)}")
    return " ".join(parts)


def countdown_text(label: str, seconds: int) -> str:
    return f"จะ{clean(label)}ใน {seconds} วินาที พูดว่ายกเลิกเพื่อหยุดได้ค่ะ"


def result_text(text: str, resolved: list, rejected: list, results: list) -> str:
    """One sentence for the end of a command (same cases as controller._summary)."""
    if not resolved:
        return rejected_text(rejected[0]) if rejected else NOT_UNDERSTOOD
    if len(results) == 1:
        item, outcome = results[0]
        return _one_result(item, outcome)
    done = sum(1 for _item, outcome in results if not _failed(outcome))
    cancelled = sum(1 for _item, outcome in results if outcome == "cancelled")
    errors = len(results) - done - cancelled
    if done == 0:
        return "ยกเลิกแล้วค่ะ" if errors == 0 else "ทำไม่สำเร็จค่ะ"
    sentence = f"ทำแล้ว {done} คำสั่ง"
    if errors:
        sentence += f" ไม่สำเร็จ {errors} คำสั่ง"
    if cancelled:
        sentence += f" ยกเลิก {cancelled} คำสั่ง"
    return sentence + "ค่ะ"


def rejected_text(exc) -> str:
    """Thai rejection messages are read as they are; English internal ones are not."""
    message = clean(str(exc))
    if not message or not _THAI.search(message):
        return NOT_UNDERSTOOD
    if message.startswith("ไม่เข้าใจคำสั่ง"):
        return NOT_UNDERSTOOD   # do not read the whole misheard sentence back
    message = message.replace(" ถูกปิดใช้ไว้ใน Voice Settings", " ถูกปิดใช้ไว้")
    return polite(message)


def _failed(outcome: str) -> bool:
    return outcome == "cancelled" or outcome.startswith("error")


def _explains(item, outcome: str) -> bool:
    """Handlers return English for success ("searched ร้านกาแฟ") and Thai to explain
    why nothing happened ("Chrome ไม่ได้เปิดอยู่แล้ว"). Ignore the spoken names/queries."""
    rest = outcome
    for value in item.action.args.values():
        if isinstance(value, str) and value:
            rest = rest.replace(value, " ")
    return bool(_THAI.search(rest))


def _one_result(item, outcome: str) -> str:
    if outcome == "cancelled":
        return "ยกเลิกแล้วค่ะ"
    if outcome.startswith("error"):
        return join(spoken_label(item.label), "ไม่สำเร็จค่ะ")
    level = _RESULT_LEVEL.match(outcome)
    if level:   # "เพิ่มเสียง" -> say where it ended up
        return f"{_LEVEL_WORDS[level.group(1)]} {level.group(2)}% แล้วค่ะ"
    if _explains(item, outcome):
        return polite(clean(outcome))
    return join(spoken_label(item.label), "แล้วค่ะ")
