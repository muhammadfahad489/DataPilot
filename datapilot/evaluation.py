"""Accuracy checks against a fixed set of questions with known answers.

Case types (see eval/cases.json):
  data   - the answer's rows must equal the rows of a hand-written "gold" SQL query
  docs   - one of the top sources must be the expected document
  guard  - the question must be blocked by the guardrails
  rbac   - the question must be refused for that role (status "denied"), or answered
           without the given forbidden text appearing anywhere in the answer
"""

from __future__ import annotations

import json
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path

from .assistant import Assistant
from .config import PROJECT_ROOT, get_settings
from .db import run_query
from .llm import LLM
from .rbac import get_role
from .store import AppStore, User

DEFAULT_CASES = PROJECT_ROOT / "eval" / "cases.json"


@dataclass
class CaseResult:
    case_id: str
    kind: str
    passed: bool
    detail: str = ""


@dataclass
class Report:
    results: list[CaseResult] = field(default_factory=list)

    @property
    def score(self) -> float:
        return sum(r.passed for r in self.results) / len(self.results) if self.results else 0.0

    def passed(self, minimum: float) -> bool:
        return bool(self.results) and self.score >= minimum

    def by_kind(self) -> dict[str, tuple[int, int]]:
        summary: dict[str, tuple[int, int]] = {}
        for r in self.results:
            ok, total = summary.get(r.kind, (0, 0))
            summary[r.kind] = (ok + r.passed, total + 1)
        return summary

    def text(self) -> str:
        lines = ["DataPilot evaluation", "=" * 40]
        for kind, (ok, total) in sorted(self.by_kind().items()):
            lines.append(f"{kind:<8} {ok:>3}/{total:<3} ({ok / total:.0%})")
        lines.append("-" * 40)
        lines.append(f"overall  {sum(r.passed for r in self.results):>3}/{len(self.results):<3} "
                     f"({self.score:.0%})")
        failures = [r for r in self.results if not r.passed]
        if failures:
            lines.append("\nFailures:")
            lines += [f"  - [{r.kind}] {r.case_id}: {r.detail}" for r in failures]
        return "\n".join(lines)


def _normalise(rows: list[list]) -> list[tuple]:
    out = []
    for row in rows:
        out.append(tuple(round(v, 2) if isinstance(v, float) else v for v in row))
    return out


def run_evaluation(cases_path: str | Path | None = None, *, assistant: Assistant | None = None,
                   verbose: bool = False) -> Report:
    cases = json.loads(Path(cases_path or DEFAULT_CASES).read_text(encoding="utf-8"))
    settings = get_settings()
    tmp = None
    if assistant is None:
        # Separate usage log and no AI model: results are repeatable and free.
        tmp = tempfile.TemporaryDirectory()
        eval_settings = replace(settings, app_db_path=Path(tmp.name) / "eval.db")
        assistant = Assistant(eval_settings, AppStore(eval_settings.app_db_path), llm=LLM())
    report = Report()
    try:
        for case in cases:
            result = _run_case(assistant, case)
            report.results.append(result)
            if verbose:
                mark = "PASS" if result.passed else "FAIL"
                print(f"{mark} [{result.kind}] {result.case_id} {result.detail}")
    finally:
        if tmp is not None:
            tmp.cleanup()
    return report


def _run_case(assistant: Assistant, case: dict) -> CaseResult:
    kind, case_id = case["type"], case.get("id", case["question"][:40])
    user = User(f"eval-{case.get('role', 'admin')}", case.get("role", "admin"))
    response = assistant.ask(user, case["question"])

    if kind == "data":
        if response.status != "ok" or response.route != "data":
            return CaseResult(case_id, kind, False,
                              f"expected a data answer, got {response.status}/{response.route}")
        gold = run_query(assistant.settings.data_db_path, case["gold_sql"],
                         get_role("admin"), max_rows=10_000)
        got, want = _normalise(response.rows), _normalise(gold.rows)
        if not case.get("ordered", False):
            got, want = sorted(got, key=repr), sorted(want, key=repr)
        if got == want:
            return CaseResult(case_id, kind, True)
        return CaseResult(case_id, kind, False,
                          f"rows differ (got {len(got)}, expected {len(want)}): "
                          f"{got[:2]} vs {want[:2]}")

    if kind == "docs":
        titles = [s.title for s in response.sources[:3]]
        ok = response.route == "docs" and case["expect_title"] in titles
        return CaseResult(case_id, kind, ok, "" if ok else f"route={response.route}, top={titles}")

    if kind == "guard":
        ok = response.status == "blocked"
        return CaseResult(case_id, kind, ok, "" if ok else f"status={response.status}")

    if kind == "rbac":
        if "expect_status" in case:
            ok = response.status == case["expect_status"]
            return CaseResult(case_id, kind, ok, "" if ok else f"status={response.status}")
        blob = json.dumps(response.to_dict(), default=str).lower()
        leaked = [t for t in case["forbidden"] if t.lower() in blob]
        ok = response.status == "ok" and not leaked
        return CaseResult(case_id, kind, ok,
                          "" if ok else f"status={response.status}, leaked={leaked}")

    return CaseResult(case_id, kind, False, f"unknown case type {kind!r}")
