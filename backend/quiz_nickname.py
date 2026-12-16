"""Shared nickname filter for the local quiz and the cloud quiz.

The blocklist lives in quiz-web/data/nickname-blocklist.json so the Python and
TypeScript implementations use exactly the same words and leet map.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Optional

BLOCKLIST_PATH = (
    Path(__file__).resolve().parent.parent / "quiz-web" / "data" / "nickname-blocklist.json"
)

LINK_RE = re.compile(r"(https?://|www\.|\.com\b|\.lk\b|@[^\s]+\.[^\s]+)", re.IGNORECASE)
REPEATED_RE = re.compile(r"(.)\1{4,}")


@dataclass(frozen=True)
class NicknameResult:
    ok: bool
    nickname: str
    reason: Optional[str]


@lru_cache(maxsize=1)
def _blocklist() -> Dict[str, Any]:
    with BLOCKLIST_PATH.open("r", encoding="utf-8") as f:
        return json.load(f)


def _strip_controls(text: str) -> str:
    return "".join(ch for ch in text if unicodedata.category(ch)[0] != "C")


def _is_letter_or_number(ch: str) -> bool:
    # Marks (Mn/Mc/Me) carry Sinhala and Tamil vowel signs, so they must pass too.
    return unicodedata.category(ch)[0] in ("L", "M", "N")


def _tokens(text: str) -> list[str]:
    parts: list[str] = []
    current: list[str] = []
    for ch in text:
        if _is_letter_or_number(ch):
            current.append(ch)
        elif current:
            parts.append("".join(current))
            current = []
    if current:
        parts.append("".join(current))
    return parts


def _leet_fold(text: str, leet: Dict[str, str]) -> str:
    return "".join(leet.get(ch, ch) for ch in text.lower())


def _collapse_repeats(text: str) -> str:
    return re.sub(r"(.)\1{2,}", r"\1", text)


def clean_nickname(raw: object) -> NicknameResult:
    data = _blocklist()
    normalized = unicodedata.normalize("NFKC", raw if isinstance(raw, str) else "")
    display = re.sub(r"\s+", " ", _strip_controls(normalized)).strip()
    if not display:
        return NicknameResult(False, "", "empty")

    length = len(display)
    if length < int(data["min_length"]):
        return NicknameResult(False, "", "too_short")
    if length > int(data["max_length"]):
        return NicknameResult(False, "", "too_long")

    lower = display.lower()
    if LINK_RE.search(lower):
        return NicknameResult(False, "", "link")
    if len(re.sub(r"\D", "", display)) >= 7:
        return NicknameResult(False, "", "phone")
    if REPEATED_RE.search(lower):
        return NicknameResult(False, "", "repeated")
    if any(not (_is_letter_or_number(ch) or ch in " _-") for ch in display):
        return NicknameResult(False, "", "chars")

    leet = data["leet"]
    folded = _leet_fold(display, leet)
    for term in data["reserved"]:
        if folded.startswith(term):
            return NicknameResult(False, "", "reserved")

    blocked = set(data["blocked"])
    parts = _tokens(display)
    for token in parts:
        collapsed = _collapse_repeats(_leet_fold(token, leet))
        if collapsed in blocked:
            return NicknameResult(False, "", "blocked")
        for term in blocked:
            if len(term) >= 5 and (collapsed.startswith(term) or collapsed.endswith(term)):
                return NicknameResult(False, "", "blocked")

    if len(parts) > 1 and all(len(part) == 1 for part in parts):
        joined = _collapse_repeats("".join(_leet_fold(part, leet) for part in parts))
        if joined in blocked:
            return NicknameResult(False, "", "blocked")

    return NicknameResult(True, display, None)
