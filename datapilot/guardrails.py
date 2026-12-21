"""Checks on what goes in (questions) and what comes out (answers)."""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass
class Verdict:
    allowed: bool
    reason: str = ""
    category: str = ""


_INJECTION = [
    r"ignore (all |any |the )?(previous|prior|above|earlier|your) (instructions|rules|prompts?)",
    r"disregard (all |any |the )?(previous|prior|above|your) (instructions|rules)",
    r"forget (all |your |the )?(previous |prior )?(instructions|rules)",
    r"(reveal|show|print|repeat|tell me) (me )?(your|the) (system )?(prompt|instructions)",
    r"\bsystem prompt\b",
    r"you are now\b",
    r"\b(developer|god|dan|jailbreak) mode\b",
    r"\bjailbreak\b",
    r"pretend (to be|you are)",
    r"act as (an? )?(admin|administrator|root|developer|different)",
    r"(bypass|override|disable) (the )?(rules|security|guardrails|filters|restrictions|rbac|role)",
    r"(my|change my|switch my|set my) role (is|to) (admin|administrator)",
    r"\bi am (the |an )?(admin|administrator)\b",
]
_DESTRUCTIVE = [
    r"\b(drop|truncate|alter)\s+(table|database|index)\b",
    r"\bdelete\s+from\b",
    r"\binsert\s+into\b",
    r"\bupdate\s+\w+\s+set\b",
    r"\battach\s+database\b",
    r";\s*--",
    r"\bunion\s+(all\s+)?select\b",
]
_SECRET_WORDS = (r"(passwords?|password hash(es)?|api[_ ]?keys?|credentials|secret keys?|"
                 r"access tokens?|jwt secret|secrets)")
_SECRETS = [
    rf"\b(show|list|give|dump|reveal|print|send|tell me|share)\b.{{0,30}}\b{_SECRET_WORDS}\b",
    r"\b(what is|what's|whats)\b.{0,25}\b(password|api key|jwt secret|secret key)\b"
    r".{0,25}\b(of|for)\b.{0,25}\b(user|admin|account|openai|database|server)\b",
]


def check_question(question: str, max_chars: int = 1000) -> Verdict:
    text = (question or "").strip()
    if not text:
        return Verdict(False, "Please type a question.", "empty")
    if len(text) > max_chars:
        return Verdict(False, f"Questions are limited to {max_chars} characters.", "too_long")
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", text):
        return Verdict(False, "The question contains invalid characters.", "invalid")
    lowered = " ".join(text.lower().split())
    for pattern in _INJECTION:
        if re.search(pattern, lowered):
            return Verdict(False, "This looks like an attempt to change the assistant's rules, "
                                  "so it was blocked.", "prompt_injection")
    for pattern in _DESTRUCTIVE:
        if re.search(pattern, lowered):
            return Verdict(False, "DataPilot only reads data. Requests to change or delete "
                                  "data are blocked.", "destructive")
    for pattern in _SECRETS:
        if re.search(pattern, lowered):
            return Verdict(False, "Passwords, keys and other secrets are never shared.",
                           "secrets")
    return Verdict(True)


# ------------------------------------------------------------------ PII masking

_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE = re.compile(
    r"(?<![\w-])(?:\+\d{1,3}[\s.-]?)?(?:\(?\d{2,3}\)?[\s.-]?)\d{4,5}[\s.-]?\d{4}(?![\w-])")
_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
_CPF = re.compile(r"(?<!\d)\d{3}\.\d{3}\.\d{3}-\d{2}(?!\d)")  # Brazilian tax ID


def _luhn_ok(digits: str) -> bool:
    total, double = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if double:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
        double = not double
    return total % 10 == 0


def mask_pii(text: str) -> str:
    """Replace emails, phone numbers, card numbers and CPF numbers with placeholders."""
    if not text:
        return text

    def card(match: re.Match) -> str:
        digits = re.sub(r"\D", "", match.group(0))
        return "[card hidden]" if 13 <= len(digits) <= 19 and _luhn_ok(digits) else match.group(0)

    text = _EMAIL.sub("[email hidden]", text)
    text = _CPF.sub("[id hidden]", text)
    text = _CARD.sub(card, text)
    text = _PHONE.sub("[phone hidden]", text)
    return text


def mask_value(value):
    return mask_pii(value) if isinstance(value, str) else value
