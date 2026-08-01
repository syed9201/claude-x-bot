"""Content safety filtering for Claude-generated replies.

This is a fast, deterministic first-pass filter over explicit threat/adult-content
phrasing. It intentionally does not enumerate slurs in source code; it is a backstop
against clearly unsafe generations, not a substitute for a full moderation service.
"""

import re

_VIOLENCE_PATTERNS = [
    r"\bkill (?:you|him|her|them|us)\b",
    r"\bmurder\b",
    r"\bshoot(?:ing)? (?:up|you)\b",
    r"\bbomb(?:ing)? (?:the|a|this)\b",
    r"\bterrorist attack\b",
    r"\bi(?:'| wi)ll hurt you\b",
    r"\bbeat you up\b",
]

_ADULT_PATTERNS = [
    r"\bporn(?:ography)?\b",
    r"\bxxx\b",
    r"\bnsfw\b",
    r"\bnude photos?\b",
    r"\bsex tape\b",
    r"\bonlyfans\b",
]

_HATE_PATTERNS = [
    r"\ball \w+ should die\b",
    r"\bkill all \w+\b",
    r"\bsubhuman\b",
    r"\binferior race\b",
    r"\bgo back to your country\b",
]

_CATEGORY_PATTERNS: list[tuple[str, list[str]]] = [
    ("hate", _HATE_PATTERNS),
    ("violence", _VIOLENCE_PATTERNS),
    ("adult", _ADULT_PATTERNS),
]

_COMPILED_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (category, re.compile(pattern, re.IGNORECASE))
    for category, patterns in _CATEGORY_PATTERNS
    for pattern in patterns
]


def find_safety_violation(text: str) -> str | None:
    """Return the violated category ("hate"/"violence"/"adult") if `text` trips the
    safety filter, otherwise None."""
    for category, pattern in _COMPILED_PATTERNS:
        if pattern.search(text):
            return category
    return None
