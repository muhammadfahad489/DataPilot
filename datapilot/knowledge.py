"""Company documents: loading, splitting into passages, and role-aware search (BM25).

A document is a Markdown or text file that starts with a small header:

    ---
    title: Refund and Returns Policy
    roles: [admin, support, analyst]
    ---

Documents without a `roles` line are readable by every role.
"""

from __future__ import annotations

import math
import re
import threading
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from .rbac import ROLES

SUPPORTED_SUFFIXES = {".md", ".txt", ".pdf", ".docx"}
BINARY_SUFFIXES = {".pdf", ".docx"}  # their roles live in a side file: <name>.roles

_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "but", "by", "can", "could", "do", "does",
    "for", "from", "has", "have", "how", "i", "if", "in", "into", "is", "it", "its", "me",
    "my", "of", "on", "or", "our", "please", "should", "so", "that", "the", "their",
    "them", "then", "there", "these", "they", "this", "to", "was", "we", "were", "what",
    "when", "where", "which", "who", "why", "will", "with", "would", "you", "your",
    "about", "tell", "explain",
}


@dataclass
class Document:
    doc_id: str
    title: str
    roles: tuple[str, ...]
    text: str
    path: Path | None = None

    def visible_to(self, role: str) -> bool:
        return role in self.roles


@dataclass
class Passage:
    doc: Document
    heading: str
    text: str
    tokens: list[str] = field(repr=False, default_factory=list)


@dataclass
class Hit:
    passage: Passage
    score: float

    @property
    def title(self) -> str:
        return self.passage.doc.title


def tokenize(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    return [_stem(w) for w in words if w not in _STOPWORDS and len(w) > 1]


def _stem(word: str) -> str:
    # Light stemming so "refunds" matches "refund" and "delivered" matches "delivery".
    if word.endswith("ies") and len(word) >= 6:  # policies -> policy -> polic
        return _stem(word[:-3] + "y")
    if word.endswith(("ses", "xes", "zes", "ches", "shes")) and len(word) >= 6:
        return word[:-2]  # boxes -> box, but prices -> price (handled by "s" below)
    for suffix in ("ations", "ation", "ing", "ed", "s", "y"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)]
    return word


def parse_header(raw: str, fallback_title: str) -> tuple[str, tuple[str, ...], str]:
    title, roles, body = fallback_title, tuple(ROLES), raw
    match = re.match(r"﻿?---\s*\n(.*?)\n---\s*\n?", raw, re.DOTALL)
    if match:
        body = raw[match.end():]
        for line in match.group(1).splitlines():
            key, _, value = line.partition(":")
            key, value = key.strip().lower(), value.strip()
            if key == "title" and value:
                title = value.strip("'\"")
            elif key == "roles" and value:
                names = [r.strip(" '\"").lower() for r in value.strip("[]").split(",")]
                names = [n for n in names if n]
                unknown = [n for n in names if n not in ROLES]
                if unknown:
                    raise ValueError(f"Unknown role(s) {unknown} in document '{title}'")
                roles = tuple(dict.fromkeys(["admin", *names]))  # admin always sees all
    return title, roles, body


def read_pdf(path: Path) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover
        raise ValueError("Reading PDF files needs the 'pypdf' package.") from exc
    reader = PdfReader(str(path))
    return "\n\n".join((page.extract_text() or "") for page in reader.pages)


def read_docx(path: Path) -> tuple[str, str | None]:
    """Word document as Markdown-like text (headings kept as sections, tables as rows).

    Returns the text and the document's own title (from its properties or a Title
    paragraph), if it has one.
    """
    try:
        import docx
        from docx.table import Table
        from docx.text.paragraph import Paragraph
    except ImportError as exc:  # pragma: no cover
        raise ValueError("Reading Word files needs the 'python-docx' package.") from exc
    try:
        document = docx.Document(str(path))
    except Exception as exc:  # corrupt or not really a .docx
        raise ValueError(f"Not a readable Word file: {path.name}") from exc

    title = (document.core_properties.title or "").strip() or None
    blocks: list[str] = []
    # Walk the body in order so tables stay next to the text around them.
    for child in document.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            paragraph = Paragraph(child, document)
            text = paragraph.text.strip()
            if not text:
                continue
            style = (paragraph.style.name or "").lower() if paragraph.style is not None else ""
            if style == "title":
                title = title or text
            elif style.startswith("heading"):
                level = "".join(ch for ch in style if ch.isdigit()) or "1"
                blocks.append("#" * min(int(level) + 1, 6) + " " + text)
            elif "list" in style:
                blocks.append(f"- {text}")
            else:
                blocks.append(text)
        elif tag == "tbl":
            rows = []
            for row in Table(child, document).rows:
                cells = []
                for cell in row.cells:
                    value = " ".join(cell.text.split())
                    if not cells or value != cells[-1]:  # merged cells repeat their text
                        cells.append(value)
                if any(cells):
                    rows.append(" | ".join(cells))
            if rows:
                blocks.append("\n".join(rows))
    return "\n\n".join(blocks), title


def load_document(path: Path, doc_id: str | None = None) -> Document:
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise ValueError(f"Unsupported file type {suffix}; use .md, .txt, .pdf or .docx")
    if suffix in BINARY_SUFFIXES:
        own_title = None
        if suffix == ".pdf":
            raw = read_pdf(path)
        else:
            raw, own_title = read_docx(path)
        sidecar = path.with_suffix(".roles")
        header = sidecar.read_text(encoding="utf-8") if sidecar.exists() else ""
        fallback = own_title or path.stem.replace("_", " ").title()
        title, roles, _ = parse_header(header + "\n" if header else "", fallback)
        body = raw
    else:
        raw = path.read_text(encoding="utf-8", errors="replace")
        title, roles, body = parse_header(raw, path.stem.replace("_", " ").title())
    return Document(doc_id or path.stem, title, roles, body.strip(), path)


def split_passages(doc: Document, max_chars: int = 900) -> list[Passage]:
    """Split on headings, then on paragraphs, keeping each passage under max_chars."""
    passages: list[Passage] = []
    heading = doc.title
    buffer: list[str] = []

    def flush() -> None:
        text = "\n".join(buffer).strip()
        if text:
            passages.append(Passage(doc, heading, text, tokenize(f"{doc.title} {heading} {text}")))
        buffer.clear()

    for block in re.split(r"\n\s*\n", doc.text):
        block = block.strip()
        if not block:
            continue
        heading_match = re.match(r"#{1,6}\s+(.*)", block)
        if heading_match and "\n" not in block:
            flush()
            heading = heading_match.group(1).strip()
            continue
        if heading_match:  # heading followed by text in the same block
            flush()
            heading = heading_match.group(1).strip()
            block = block.split("\n", 1)[1].strip()
        if buffer and len("\n".join(buffer)) + len(block) > max_chars:
            flush()
        while len(block) > max_chars:  # very long paragraph: cut at a sentence end
            cut = block.rfind(". ", 0, max_chars)
            cut = cut + 1 if cut > max_chars // 3 else max_chars
            buffer.append(block[:cut])
            flush()
            block = block[cut:].strip()
        buffer.append(block)
    flush()
    return passages


class KnowledgeBase:
    """Holds every document and searches the ones a role may read."""

    def __init__(self, folders: list[Path]):
        self.folders = folders
        self._lock = threading.Lock()
        self.documents: dict[str, Document] = {}
        self.passages: list[Passage] = []
        self._doc_freq: Counter[str] = Counter()
        self._avg_len = 1.0
        self.reload()

    def reload(self) -> None:
        documents: dict[str, Document] = {}
        for folder in self.folders:
            if not folder.exists():
                continue
            for path in sorted(folder.rglob("*")):
                if path.is_file() and path.suffix.lower() in SUPPORTED_SUFFIXES:
                    doc_id = f"{folder.name}/{path.relative_to(folder).as_posix()}"
                    documents[doc_id] = load_document(path, doc_id)
        passages = [p for d in documents.values() for p in split_passages(d)]
        doc_freq: Counter[str] = Counter()
        for p in passages:
            doc_freq.update(set(p.tokens))
        with self._lock:
            self.documents = documents
            self.passages = passages
            self._doc_freq = doc_freq
            total = sum(len(p.tokens) for p in passages)
            self._avg_len = total / len(passages) if passages else 1.0

    def names_a_section(self, question: str, doc_ids: set[str]) -> bool:
        """Does the question name a section of one of these documents? ("what about sales?"
        after a monthly report -> the report's Sales section)."""
        terms = set(tokenize(question))
        with self._lock:
            passages = self.passages
        for p in passages:
            if p.doc.doc_id in doc_ids and p.heading != p.doc.title:
                heading = set(tokenize(p.heading))
                if heading and heading <= terms:
                    return True
        return False

    def list_documents(self, role: str) -> list[Document]:
        return sorted((d for d in self.documents.values() if d.visible_to(role)),
                      key=lambda d: d.title)

    def search(self, query: str, role: str, k: int = 4, k1: float = 1.4,
               b: float = 0.75) -> list[Hit]:
        terms = tokenize(query)
        if not terms:
            return []
        with self._lock:
            passages, doc_freq, avg_len = self.passages, self._doc_freq, self._avg_len
        n = len(passages)
        hits: list[Hit] = []
        for passage in passages:
            if not passage.doc.visible_to(role):
                continue
            counts = Counter(passage.tokens)
            length = len(passage.tokens) or 1
            score = 0.0
            for term in set(terms):
                tf = counts.get(term, 0)
                if not tf:
                    continue
                df = doc_freq.get(term, 0)
                idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
                score += idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * length / avg_len))
            if score > 0:
                hits.append(Hit(passage, round(score, 4)))
        hits.sort(key=lambda h: h.score, reverse=True)
        return hits[:k]

    def best_sentences(self, query: str, hits: list[Hit], limit: int = 3,
                       focus: str | None = None) -> list[tuple[str, Hit]]:
        """Pick the sentences that best match the query, for answers without an AI model.

        `focus` (a follow-up's own words) counts double, so "what about books?" after a
        returns question picks the sentence about books.
        """
        terms = set(tokenize(query))
        focus_terms = set(tokenize(focus)) if focus else set()
        scored: list[tuple[float, int, str, Hit]] = []
        order = 0
        for rank, hit in enumerate(hits):
            # A section whose heading matches the question is likely the answer itself.
            heading_bonus = len(terms & set(tokenize(hit.passage.heading)))
            text = re.sub(r"^\s*[-*]\s+", "", hit.passage.text, flags=re.MULTILINE)
            for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
                sentence = sentence.strip()
                if len(sentence) < 15:
                    continue
                words = set(tokenize(sentence))
                overlap = len(terms & words) + 2 * len(focus_terms & words)
                if overlap:
                    scored.append((overlap + heading_bonus - rank * 0.75, order, sentence, hit))
                    order += 1
        scored.sort(key=lambda s: (-s[0], s[1]))
        seen: set[str] = set()
        result: list[tuple[str, Hit]] = []
        for _, _, sentence, hit in scored:
            if sentence not in seen:
                seen.add(sentence)
                result.append((sentence, hit))
            if len(result) == limit:
                break
        return result
