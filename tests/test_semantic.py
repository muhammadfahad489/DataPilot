import contextlib
import itertools

import pytest

from datapilot.db import AccessDeniedError, run_query
from datapilot.rbac import ROLES, get_role
from datapilot.semantic import (
    DIMENSIONS,
    METRICS,
    Plan,
    SemanticParser,
    Vocabulary,
    format_value,
    summarize,
)


@pytest.fixture(scope="module")
def parser(data_dir):
    from datapilot.config import get_settings

    return SemanticParser(Vocabulary.from_db(get_settings().data_db_path))


@pytest.mark.parametrize("question, metric, dimension", [
    ("What is the total revenue?", "revenue", None),
    ("Revenue by month", "revenue", "month"),
    ("monthly sales trend", "revenue", "month"),
    ("How many orders by status?", "orders", "status"),
    ("average order value per year", "aov", "year"),
    ("Average review score by category", "avg_review", "category"),
    ("how long does delivery take by state", "delivery_days", "state"),
    ("late delivery rate by month", "late_rate", "month"),
    ("best selling products", "items_sold", "product"),
    ("How many customers do we have?", "customers", None),
    ("How many customers by state?", "customers", "state"),
    ("Top 5 customers by revenue", "revenue", "customer"),
    ("Which customers spent the most?", "revenue", "customer"),
    ("freight cost by state", "freight", "state"),
    ("revenue by payment method", "revenue", "payment"),
    ("orders per weekday", "orders", "weekday"),
    ("sales by seller", "revenue", "seller"),
    ("sales by city", "revenue", "city"),
])
def test_understands_metric_and_breakdown(parser, question, metric, dimension):
    plan = parser.parse(question)
    assert plan is not None
    assert (plan.metric, plan.dimension) == (metric, dimension)


def test_filters(parser):
    plan = parser.parse("electronics revenue in SP during November 2025")
    assert (plan.category, plan.state, plan.year, plan.month) == ("electronics", "SP", "2025", 11)
    plan = parser.parse("top 3 cities by orders in 2024")
    assert plan.limit == 3 and plan.year == "2024" and plan.dimension == "city"
    plan = parser.parse("how many orders were cancelled")
    assert plan.status == "canceled"
    plan = parser.parse("revenue in Curitiba")
    assert plan.city == "Curitiba"


def test_may_is_only_a_month_in_context(parser):
    assert parser.parse("revenue in may 2025").month == 5
    assert parser.parse("revenue in may").month == 5
    assert parser.parse("may I see revenue by category").month is None


def test_lowest_and_fastest_sort_ascending(parser):
    assert parser.parse("lowest 3 categories by revenue").ascending
    assert parser.parse("fastest states by delivery time").ascending
    assert not parser.parse("top categories by revenue").ascending


def test_unrelated_questions_are_not_guessed(parser):
    for question in ("What is the weather today?", "Can a customer return an item?", "hello"):
        assert parser.parse(question) is None


def test_customer_breakdown_hides_names_for_roles_without_pii(parser):
    assert parser.parse("top customers by revenue", ROLES["analyst"]).use_customer_id
    assert not parser.parse("top customers by revenue", ROLES["admin"]).use_customer_id


def test_every_metric_and_breakdown_runs(settings):
    """Every combination produces valid SQL; only role limits may refuse it."""
    admin = get_role("admin")
    for metric, dimension in itertools.product(METRICS, [None, *DIMENSIONS]):
        plan = Plan(metric=metric, dimension=dimension, year="2025")
        if plan.unsupported_reason():
            with pytest.raises(ValueError):
                plan.to_sql()
            continue
        result = run_query(settings.data_db_path, plan.to_sql(), admin)
        assert result.columns, (metric, dimension)
        assert isinstance(summarize(plan, result.columns, result.rows), str)


def test_restricted_roles_get_clean_refusals_not_errors(settings):
    for role_name, metric, dimension in itertools.product(
            ["analyst", "support", "marketing"], METRICS, [None, *DIMENSIONS]):
        role = get_role(role_name)
        plan = Plan(metric=metric, dimension=dimension,
                    use_customer_id=not role.view_pii)
        if plan.unsupported_reason():
            continue
        with contextlib.suppress(AccessDeniedError):
            run_query(settings.data_db_path, plan.to_sql(), role)


def test_format_value():
    assert format_value(1234.5, "money") == "R$ 1,234.50"
    assert format_value(12.345, "percent") == "12.3%"
    assert format_value(None, "money") == "no data"
    assert format_value(4.2, "score") == "4.20 / 5"
