"""The full pipeline for one question.

guardrails -> budget check -> route (data or documents) -> answer -> hide personal data
-> log usage and cost.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import asdict, dataclass, field

from .agents import DataAgent, DocsAgent, NotUnderstoodError
from .config import Settings
from .db import AccessDeniedError, QueryError
from .guardrails import check_question, mask_pii, mask_value
from .knowledge import KnowledgeBase
from .llm import LLM, LLMError, Usage, build_llm
from .rbac import get_role
from .router import DATA, DOCS, route, score
from .semantic import Plan, SemanticParser, Vocabulary, describe_plan
from .sql_guard import UnsafeSQLError
from .store import AppStore, Turn, UsageRecord, User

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
    conversation_id: str | None = None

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

    def ask(self, user: User, question: str, conversation_id: str | None = None) -> Response:
        """Answer one question. Pass the conversation_id from an earlier answer to ask a
        follow-up; raises ConversationNotFoundError for someone else's conversation."""
        started = time.perf_counter()
        role = get_role(user.role)
        question = (question or "").strip()
        usage = Usage()
        if conversation_id:
            history = self.store.recent_turns(conversation_id, user.username)
        else:
            conversation_id = self.store.start_conversation(user.username, question)
            history = []
        response, plan = self._answer(user, role, question, usage, history)

        if not role.view_pii:
            response.answer = mask_pii(response.answer)
            response.rows = [[mask_value(v) for v in row] for row in response.rows]
            for source in response.sources:
                source.snippet = mask_pii(source.snippet)
        response.conversation_id = conversation_id
        response.latency_ms = round((time.perf_counter() - started) * 1000, 1)
        response.tokens = usage.prompt_tokens + usage.completion_tokens
        response.cost_usd = usage.cost_usd

        try:
            self.store.add_turn(conversation_id, user.username, question or "(empty)",
                                response.to_dict(), asdict(plan) if plan else None)
            self.store.log(UsageRecord(
                username=user.username, role=user.role, question=question or "(empty)",
                route=response.route, engine=response.engine, status=response.status,
                latency_ms=response.latency_ms, prompt_tokens=usage.prompt_tokens,
                completion_tokens=usage.completion_tokens, cost_usd=usage.cost_usd,
                detail=None if response.status == "ok" else response.answer))
        except Exception:  # saving history/logs must never break answering
            log.exception("Could not save the conversation turn or usage log")
        return response

    def _answer(self, user: User, role, question: str, usage: Usage,
                history: list[Turn]) -> tuple[Response, Plan | None]:
        verdict = check_question(question, self.settings.max_question_chars)
        if not verdict.allowed:
            return Response(question, "blocked", "none", "none", verdict.reason,
                            notes=[f"guardrail: {verdict.category}"]), None

        notes: list[str] = []
        allow_llm = self.llm.available
        if allow_llm:
            spent = self.store.spent_today(user.username)
            if spent >= self.settings.daily_budget_usd:
                allow_llm = False
                notes.append(f"Daily AI budget of ${self.settings.daily_budget_usd:.2f} reached; "
                             "using the built-in engine only until tomorrow.")

        plan = self.parser.parse(question, role)
        last = next((t for t in reversed(history) if t.status != "blocked"), None)
        follow_up = is_follow_up(question, plan)
        chat = [(t.question, t.answer) for t in history if t.status == "ok"][-3:]

        # Follow-up to a document answer: search with the earlier question as context.
        cited = {src["document"] for src in (last.response.get("sources") or [])} if last else set()
        if last and last.route == DOCS and follow_up and (
                plan is None or self.kb.names_a_section(question, cited)):
            notes.append(f"Follow-up to: \"{last.question}\"")
            return self._docs_response(question, role, allow_llm, usage, notes, chat,
                                       search=f"{last.question} {question}"), None

        # Follow-up to a data answer: change only what the new question mentions.
        data_score, doc_score = score(question, None)
        if last and last.plan and (follow_up or plan is None) and doc_score <= data_score:
            merged = self.parser.follow_up(Plan(**last.plan), question, role)
            if merged is not None:
                notes.append(f"Follow-up understood as: {describe_plan(merged)}.")
                return self._data_response(question, role, merged, allow_llm, usage, notes,
                                           chat), merged

        try:
            chosen, route_usage = route(question, plan, self.llm, allow_llm)
        except LLMError:
            chosen, route_usage = (DATA if plan else DOCS), Usage()
        usage.add(route_usage)
        if chosen == DATA:
            return self._data_response(question, role, plan, allow_llm, usage, notes,
                                       chat), plan
        return self._docs_response(question, role, allow_llm, usage, notes, chat), None

    def _data_response(self, question: str, role, plan: Plan | None, allow_llm: bool,
                       usage: Usage, notes: list[str], chat) -> Response:
        try:
            answer = self.data_agent.answer(question, role, allow_llm=allow_llm, plan=plan,
                                            history=chat)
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

    def _docs_response(self, question: str, role, allow_llm: bool, usage: Usage,
                       notes: list[str], chat=(), search: str | None = None) -> Response:
        try:
            docs = self.docs_agent.answer(question, role, allow_llm=allow_llm,
                                          search=search, history=list(chat))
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


_FOLLOW_UP_START = re.compile(
    r"^\s*(and|what about|how about|now|same|only|just|but|also|instead|then|ok(ay)?|"
    r"what if|show (me )?(it|that|this|them)|break (it|that) down|split|for|in|by|per|"
    r"excluding|except|without|compare|versus|vs\.?)\b", re.IGNORECASE)


def is_follow_up(question: str, plan: Plan | None) -> bool:
    """Questions that only make sense with the previous one, e.g. 'and in 2024?'."""
    if _FOLLOW_UP_START.search(question):
        return True
    return plan is None and len(question.split()) <= 6
