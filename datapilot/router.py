"""Decide whether a question is about data (numbers) or documents (policies, reports)."""

from __future__ import annotations

import re

from .llm import LLM, LLMError, Usage
from .semantic import Plan

DATA = "data"
DOCS = "docs"

_DOC_STRONG = [
    r"\bpolic(y|ies)\b", r"\bprocedures?\b", r"\bprocess\b", r"\bguidelines?\b",
    r"\bplaybook\b", r"\brules?\b", r"\ballowed\b", r"\bpermitted\b", r"\bsla\b",
    r"\bprivacy\b", r"\bcommission\b", r"\bwarranty\b", r"\bcompensat", r"\bcampaign",
    r"what happens", r"\bhow (do|does|should|can|to)\b", r"\bcan (i|a|we|customers?|sellers?)\b",
    r"\bam i\b", r"\bdefinition\b", r"\bdefined?\b", r"\bmean(s|ing)?\b", r"\bexplain\b",
    r"\bwhy\b", r"\bdeadline\b", r"\beligible\b", r"\brefund", r"\breturns?\b(?! rate)",
    r"\bescalat", r"\bfees?\b(?! (total|revenue))", r"\bdata dictionary\b",
    r"\b(monthly )?report\b",
]
_DATA_WORDS = [
    r"\bhow many\b", r"\bnumber of\b", r"\btotal\b", r"\baverage\b", r"\bavg\b",
    r"\bcount\b", r"\btop\b", r"\bhighest\b", r"\blowest\b", r"\bmost\b", r"\bleast\b",
    r"\btrend\b", r"\bper\b", r"\bby\b", r"\brevenue\b", r"\bsales\b", r"\brate\b",
    r"\bpercent", r"\bcompare\b", r"\blist\b", r"\bshow me\b", r"\bsum\b", r"\bin 20\d\d\b",
]

ROUTER_PROMPT = (
    "Classify the user's question. Reply with one word: DATA if it asks for numbers, "
    "counts, totals, rankings or lists from the sales database; DOCS if it asks about "
    "policies, rules, processes, definitions or written reports."
)


def score(question: str, plan: Plan | None) -> tuple[int, int]:
    q = question.lower()
    doc_score = sum(3 for p in _DOC_STRONG if re.search(p, q))
    data_score = sum(1 for p in _DATA_WORDS if re.search(p, q))
    if plan is not None and plan.explicit_metric:
        data_score += 2
    return data_score, doc_score


def route(question: str, plan: Plan | None, llm: LLM, allow_llm: bool) -> tuple[str, Usage]:
    data_score, doc_score = score(question, plan)
    if data_score > doc_score:
        return DATA, Usage()
    if doc_score > 0:  # more document wording, or a tie: documents win
        return DOCS, Usage()
    if plan is not None and plan.explicit_metric:
        return DATA, Usage()
    if allow_llm and llm.available:
        try:
            text, usage = llm.complete(ROUTER_PROMPT, question, max_tokens=3)
            return (DATA if "DATA" in text.upper() else DOCS), usage
        except LLMError:
            pass
    return DOCS, Usage()
