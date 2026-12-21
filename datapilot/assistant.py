"""The full pipeline for one question.

guardrails -> budget check -> route (data or documents) -> answer -> hide personal data
-> log usage and cost.
"""

from __future__ import annotations

import logging
import time
from dataclasses import asdict, dataclass, field

from .agents import DataAgent, DocsAgent, NotUnderstoodError
from .config import Settings
from .db import AccessDeniedError, QueryError
from .guardrails import check_question, mask_pii, mask_value
from .knowledge import KnowledgeBase
from .llm import LLM, LLMError, Usage, build_llm
from .rbac import get_role
from .router import DATA, DOCS, route
from .semantic import SemanticParser, Vocabulary
from .sql_guard import UnsafeSQLError
from .store import AppStore, UsageRecord, User

log = logging.getLogger(__name__)


@dataclass
class Source:
    title: str
    section: str
    snippet: str
    document: str


@dataclass
class Response:
    question: str
    status: str            # ok | blocked | denied | not_understood | error
    route: str             # data | docs | none
    engine: str            # builtin | openai | none
    answer: str
    sql: str | None = None
    columns: list[str] = field(default_factory=list)
    rows: list[list] = field(default_factory=list)
    truncated: bool = False
    chart: str | None = None
    sources: list[Source] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    latency_ms: float = 0.0
    tokens: int = 0
    cost_usd: float = 0.0

    def to_dict(self) -> dict:
        return asdict(self)


class Assistant:
    def __init__(self, settings: Settings, store: AppStore, llm: LLM | None = None):
        if not settings.data_db_path.exists():
            raise FileNotFoundError(
                f"No data found at {settings.data_db_path}. "
                "Run `python -m datapilot seed` (or `import-olist`) first.")
        self.settings = settings
        self.store = store
        self.llm = llm if llm is not None else build_llm(
            settings.openai_api_key, settings.openai_model, settings.openai_timeout_s)
        self.parser = SemanticParser(Vocabulary.from_db(settings.data_db_path))
        self.kb = KnowledgeBase([settings.docs_dir, settings.reports_dir, settings.uploads_dir])
        self.data_agent = DataAgent(settings.data_db_path, self.parser, self.llm,
                                    max_rows=settings.max_rows,
                                    timeout_s=settings.query_timeout_s)
        self.docs_agent = DocsAgent(self.kb, self.llm)

    def examples(self, role_name: str) -> list[str]:
        return list(get_role(role_name).examples)

    def ask(self, user: User, question: str) -> Response:
        started = time.perf_counter()
        role = get_role(user.role)
        question = (question or "").strip()
        usage = Usage()
        response = self._answer(user, role, question, usage)

        if not role.view_pii:
            response.answer = mask_pii(response.answer)
            response.rows = [[mask_value(v) for v in row] for row in response.rows]
            for source in response.sources:
                source.snippet = mask_pii(source.snippet)
        response.latency_ms = round((time.perf_counter() - started) * 1000, 1)
        response.tokens = usage.prompt_tokens + usage.completion_tokens
        response.cost_usd = usage.cost_usd

        try:
            self.store.log(UsageRecord(
                username=user.username, role=user.role, question=question or "(empty)",
                route=response.route, engine=response.engine, status=response.status,
                latency_ms=response.latency_ms, prompt_tokens=usage.prompt_tokens,
                completion_tokens=usage.completion_tokens, cost_usd=usage.cost_usd,
                detail=None if response.status == "ok" else response.answer))
        except Exception:  # logging must never break answering
            log.exception("Could not write the usage log")
        return response

    def _answer(self, user: User, role, question: str, usage: Usage) -> Response:
        verdict = check_question(question, self.settings.max_question_chars)
        if not verdict.allowed:
            return Response(question, "blocked", "none", "none", verdict.reason,
                            notes=[f"guardrail: {verdict.category}"])

        notes: list[str] = []
        allow_llm = self.llm.available
        if allow_llm:
            spent = self.store.spent_today(user.username)
            if spent >= self.settings.daily_budget_usd:
                allow_llm = False
                notes.append(f"Daily AI budget of ${self.settings.daily_budget_usd:.2f} reached; "
                             "using the built-in engine only until tomorrow.")

        plan = self.parser.parse(question, role)
        try:
            chosen, route_usage = route(question, plan, self.llm, allow_llm)
        except LLMError:
            chosen, route_usage = (DATA if plan else DOCS), Usage()
        usage.add(route_usage)

        if chosen == DATA:
            try:
                answer = self.data_agent.answer(question, role, allow_llm=allow_llm, plan=plan)
            except NotUnderstoodError:
                return self._fallback_to_docs(question, role, allow_llm, usage, notes)
            except AccessDeniedError as exc:
                return Response(question, "denied", DATA, "builtin" if plan else "openai",
                                str(exc), notes=notes)
            except (UnsafeSQLError, QueryError, LLMError) as exc:
                return Response(question, "error", DATA, "openai" if not plan else "builtin",
                                f"Sorry, I couldn't answer that: {exc}", notes=notes)
            usage.add(answer.usage)
            notes.extend(answer.result.notes)
            return Response(question, "ok", DATA, answer.engine, answer.text,
                            sql=answer.result.sql, columns=answer.result.columns,
                            rows=answer.result.rows, truncated=answer.result.truncated,
                            chart=answer.chart, notes=notes)

        return self._docs_response(question, role, allow_llm, usage, notes)

    def _docs_response(self, question: str, role, allow_llm: bool, usage: Usage,
                       notes: list[str]) -> Response:
        try:
            docs = self.docs_agent.answer(question, role, allow_llm=allow_llm)
        except LLMError as exc:
            return Response(question, "error", DOCS, "openai", str(exc), notes=notes)
        usage.add(docs.usage)
        sources = [Source(h.passage.doc.title, h.passage.heading,
                          h.passage.text[:300] + ("..." if len(h.passage.text) > 300 else ""),
                          h.passage.doc.doc_id) for h in docs.hits]
        status = "ok" if docs.hits else "not_understood"
        return Response(question, status, DOCS, docs.engine, docs.text, sources=sources,
                        notes=notes)

    def _fallback_to_docs(self, question: str, role, allow_llm: bool, usage: Usage,
                          notes: list[str]) -> Response:
        response = self._docs_response(question, role, allow_llm, usage, notes)
        if response.status == "ok":
            return response
        examples = "; ".join(f'"{e}"' for e in self.examples(role.name))
        hint = ("Try naming a measure and a breakdown, for example " + examples + "."
                if not self.llm.available else "Try rephrasing the question.")
        return Response(question, "not_understood", DATA, "builtin",
                        f"I couldn't match that question to the data or the documents. {hint}",
                        notes=notes)
