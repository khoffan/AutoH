"""Spoken answers to AutoH's own questions (v2.2): yes / no, a list number, cancel.

Used while a confirm, pick or countdown window is open: hold the voice key and
say "ใช่", "ไม่", "สอง", "ยกเลิก" instead of using the keyboard.
"""
from __future__ import annotations

import re

from voice.intents import parse_number
from voice.matching import normalize, score

# "No" is checked first: "ไม่ใช่" contains "ใช่".
_NO = re.compile(r"^(?:ไม่ใช่|ไม่เอา|ไม่|ยกเลิก|หยุด|no|nope|cancel|stop)")
_YES = re.compile(r"^(?:ใช่|ช่าย|ชัย|ครับ|คับ|ค่ะ|คะ|โอเค|ok|okay|ตกลง|เอา|ได้|ถูก|yes|yeah|yep|sure)")
_ORDINAL = re.compile(r"^(?:(?:อัน|ข้อ|ตัว|ที่|เบอร์|หมายเลข|number|no\.?)\s*)+")   # "อันที่ 3"


def yes_no(text: str) -> bool | None:
    """True = yes, False = no, None = not an answer."""
    cleaned = normalize(text)
    if _NO.match(cleaned):
        return False
    if _YES.match(cleaned):
        return True
    return None


def is_cancel(text: str) -> bool:
    return yes_no(text) is False


def pick_index(text: str, labels: list[str]) -> int | None:
    """0-based choice from "สอง" / "2" / "อันที่สอง" / the item's name; None if unclear."""
    cleaned = _ORDINAL.sub("", normalize(text)).strip()
    number = parse_number(cleaned)
    if number is not None:
        return number - 1 if 1 <= number <= len(labels) else None
    scored = sorted(((score(cleaned, label), n) for n, label in enumerate(labels)), reverse=True)
    if scored and scored[0][0] >= 0.75 and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.1):
        return scored[0][1]
    return None
