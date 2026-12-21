"""Built-in question understanding: turns common business questions into correct SQL.

It needs no AI model. It recognises a metric ("revenue", "average review score"...),
an optional breakdown ("by month", "by category"...), and filters (year, month, state,
city, category, order status, "top 5"). Questions it cannot map return None, and the
caller can fall back to the language model when one is configured.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from .rbac import Role

MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6, "jul": 7, "aug": 8, "sep": 9,
    "sept": 9, "oct": 10, "nov": 11, "dec": 12,
}
MONTH_NAMES = {n: name.title() for name, n in MONTHS.items() if len(name) > 4 or name == "may"}
MONTH_NAMES.update({6: "June", 7: "July"})

# How each table is joined onto orders (alias o). Values: (alias, join clause, depends on).
JOINS = {
    "items": ("oi", "JOIN order_items oi ON oi.order_id = o.order_id", None),
    "products": ("p", "JOIN products p ON p.product_id = oi.product_id", "items"),
    "sellers": ("s", "JOIN sellers s ON s.seller_id = oi.seller_id", "items"),
    "customers": ("c", "JOIN customers c ON c.customer_id = o.customer_id", None),
    "reviews": ("r", "JOIN reviews r ON r.order_id = o.order_id", None),
    "payments": ("pay", "JOIN payments pay ON pay.order_id = o.order_id", None),
}
JOIN_ORDER = ["items", "products", "sellers", "customers", "reviews", "payments"]

# metric -> (SQL expression, column alias, joins, kind, extra condition)
#   kind controls number formatting; the extra condition limits which orders count.
NOT_CANCELED = "o.status <> 'canceled'"
DELIVERED = "o.status = 'delivered' AND o.delivered_at IS NOT NULL"
METRICS = {
    "revenue": ("ROUND(SUM(oi.price), 2)", "revenue", {"items"}, "money", NOT_CANCELED),
    "freight": ("ROUND(SUM(oi.freight), 2)", "freight_total", {"items"}, "money", NOT_CANCELED),
    "aov": ("ROUND(SUM(oi.price) / COUNT(DISTINCT o.order_id), 2)", "avg_order_value",
            {"items"}, "money", NOT_CANCELED),
    "orders": ("COUNT(DISTINCT o.order_id)", "orders", set(), "count", None),
    "items_sold": ("COUNT(*)", "items_sold", {"items"}, "count", NOT_CANCELED),
    "customers": ("COUNT(DISTINCT o.customer_id)", "customers", set(), "count", None),
    "avg_review": ("ROUND(AVG(r.score), 2)", "avg_review_score", {"reviews"}, "score", None),
    "delivery_days": ("ROUND(AVG(julianday(o.delivered_at) - julianday(o.purchased_at)), 1)",
                      "avg_delivery_days", set(), "days", DELIVERED),
    "late_rate": ("ROUND(100.0 * AVG(CASE WHEN date(o.delivered_at) > o.estimated_delivery "
                  "THEN 1 ELSE 0 END), 1)", "late_delivery_pct", set(), "percent", DELIVERED),
}
# With a payment-method breakdown, money comes from payments (avoids double counting).
PAYMENT_REVENUE = ("ROUND(SUM(pay.amount), 2)", "amount_paid", {"payments"}, "money", NOT_CANCELED)

# dimension -> (SQL expression, column alias, joins, is_time)
DIMENSIONS = {
    "month": ("strftime('%Y-%m', o.purchased_at)", "month", set(), True),
    "year": ("strftime('%Y', o.purchased_at)", "year", set(), True),
    "weekday": ("CASE strftime('%w', o.purchased_at) WHEN '0' THEN '7 Sunday' "
                "WHEN '1' THEN '1 Monday' WHEN '2' THEN '2 Tuesday' WHEN '3' THEN '3 Wednesday' "
                "WHEN '4' THEN '4 Thursday' WHEN '5' THEN '5 Friday' ELSE '6 Saturday' END",
                "weekday", set(), True),
    "category": ("p.category", "category", {"products"}, False),
    "product": ("p.name", "product", {"products"}, False),
    "state": ("c.state", "state", {"customers"}, False),
    "city": ("c.city", "city", {"customers"}, False),
    "payment": ("pay.method", "payment_method", {"payments"}, False),
    "seller": ("s.name", "seller", {"sellers"}, False),
    "status": ("o.status", "status", set(), False),
    "customer": ("c.customer_id", "customer", {"customers"}, False),  # see Plan.to_sql
}
LONG_LISTS = {"product", "seller", "customer", "city"}  # default to a top 10

METRIC_PATTERNS = [
    ("aov", r"average order value|\baov\b|average (basket|ticket)|avg\.? order value"),
    ("late_rate", r"\blate\b|\bdelay|on[- ]time"),
    ("freight", r"freight|shipping (cost|fee|price)s?|delivery (cost|fee)s?"),
    ("delivery_days", r"delivery time|deliver(y|ies)? take|days to (deliver|arrive)|"
                      r"shipping time|how long|time to deliver"),
    ("avg_review", r"review|rating|\bscores?\b|satisf|\bstars?\b"),
    ("customers", r"(how many|number of|count of|unique|distinct|total) (unique )?"
                  r"(customers|buyers|clients)"),
    ("items_sold", r"items sold|units|quantity|best[- ]?sell|most sold|sold the most|"
                   r"top[- ]?selling|most popular"),
    ("orders", r"\borders?\b|\bpurchases\b"),
    ("revenue", r"revenue|\bsales\b|\bgmv\b|income|turnover|spen[dt]|earn|money|\bsold\b|"
                r"made|value"),
]
DIMENSION_PATTERNS = [
    ("month", r"by month|per month|monthly|each month|month by month|over time|\btrend|"
              r"month-over-month|per-month|every month"),
    ("year", r"by year|per year|yearly|annual|each year|year over year|year-over-year"),
    ("weekday", r"day of (the )?week|weekdays?|by day\b"),
    ("category", r"categor"),
    ("product", r"\bproducts?\b"),
    ("state", r"\bstates?\b|\bregions?\b"),
    ("city", r"\bcit(y|ies)\b"),
    ("payment", r"payment|\bpay(ing)? (with|by)\b"),
    ("seller", r"sellers?|vendors?|merchants?|\bstores?\b|\bshops?\b"),
    ("status", r"\bstatus(es)?\b"),
    ("customer", r"\bcustomers?\b|\bbuyers?\b|\bclients?\b"),
]
STATUS_WORDS = {"delivered": "delivered", "shipped": "shipped", "canceled": "canceled",
                "cancelled": "canceled", "processing": "processing"}


@dataclass
class Vocabulary:
    categories: list[str] = field(default_factory=list)
    states: list[str] = field(default_factory=list)
    cities: list[str] = field(default_factory=list)

    @classmethod
    def from_db(cls, path: Path) -> Vocabulary:
        conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
        try:
            def col(sql: str) -> list[str]:
                return [r[0] for r in conn.execute(sql) if r[0]]
            return cls(
                categories=col("SELECT DISTINCT category FROM products"),
                states=col("SELECT DISTINCT state FROM customers"),
                cities=col("SELECT DISTINCT city FROM customers"),
            )
        finally:
            conn.close()


@dataclass
class Plan:
    metric: str
    dimension: str | None = None
    year: str | None = None
    month: int | None = None
    state: str | None = None
    city: str | None = None
    category: str | None = None
    status: str | None = None
    limit: int | None = None
    ascending: bool = False
    use_customer_id: bool = False  # roles without PII see customer IDs instead of names
    explicit_metric: bool = True   # False when the metric was assumed (defaults to revenue)

    def metric_def(self) -> tuple:
        if self.dimension == "payment" and self.metric in ("revenue", "aov"):
            return PAYMENT_REVENUE
        return METRICS[self.metric]

    @property
    def kind(self) -> str:
        return self.metric_def()[3]

    @property
    def is_time(self) -> bool:
        return bool(self.dimension and DIMENSIONS[self.dimension][3])

    @property
    def chart(self) -> str | None:
        if not self.dimension:
            return None
        return "line" if self.dimension in ("month", "year") else "bar"

    def to_sql(self) -> str:
        expr, alias, joins, _kind, condition = self.metric_def()
        joins = set(joins)
        where: list[str] = []
        if self.status:
            where.append(f"o.status = '{self.status}'")
            if condition and condition != NOT_CANCELED:
                where.append(condition)
        elif condition:
            where.append(condition)

        select = []
        dim_expr = dim_alias = None
        if self.dimension:
            dim_expr, dim_alias, dim_joins, _ = DIMENSIONS[self.dimension]
            if self.dimension == "customer":
                # Group by the ID: two customers can share a name.
                dim_expr = ("c.customer_id" if self.use_customer_id
                            else "c.name || ' (' || c.customer_id || ')'")
            joins |= dim_joins
            select.append(f"{dim_expr} AS {dim_alias}")
        select.append(f"{expr} AS {alias}")

        if self.year and self.month:
            where.append(f"strftime('%Y-%m', o.purchased_at) = '{self.year}-{self.month:02d}'")
        elif self.year:
            where.append(f"strftime('%Y', o.purchased_at) = '{self.year}'")
        elif self.month:
            where.append(f"CAST(strftime('%m', o.purchased_at) AS INTEGER) = {self.month}")
        if self.state:
            joins.add("customers")
            where.append(f"c.state = '{_sql_str(self.state)}'")
        if self.city:
            joins.add("customers")
            where.append(f"c.city = '{_sql_str(self.city)}'")
        if self.category:
            joins.add("products")
            where.append(f"p.category = '{_sql_str(self.category)}'")

        # Pull in the joins each join depends on.
        for name in list(joins):
            dep = JOINS[name][2]
            while dep:
                joins.add(dep)
                dep = JOINS[dep][2]

        lines = [f"SELECT {', '.join(select)}", "FROM orders o"]
        lines += [JOINS[name][1] for name in JOIN_ORDER if name in joins]
        if where:
            lines.append("WHERE " + "\n  AND ".join(where))
        if self.dimension:
            lines.append(f"GROUP BY {dim_alias}")
            if self.is_time and self.limit is None:
                lines.append(f"ORDER BY {dim_alias}")
            else:
                direction = "ASC" if self.ascending else "DESC"
                lines.append(f"ORDER BY {alias} {direction}, {dim_alias}")
            limit = self.limit or (10 if self.dimension in LONG_LISTS else None)
            if limit:
                lines.append(f"LIMIT {int(limit)}")
        return "\n".join(lines)


def _sql_str(value: str) -> str:
    return value.replace("'", "''")


def _norm(text: str) -> str:
    return re.sub(r"[_\-]+", " ", text.lower())


class SemanticParser:
    def __init__(self, vocabulary: Vocabulary):
        self.vocab = vocabulary

    def parse(self, question: str, role: Role | None = None) -> Plan | None:
        q = " " + _norm(question).strip() + " "

        metric = next((m for m, pat in METRIC_PATTERNS if re.search(pat, q)), None)
        # "customers" as a breakdown should not also be the metric, and vice versa.
        dimension = None
        for dim, pat in DIMENSION_PATTERNS:
            if dim == "customer" and metric == "customers":
                continue
            if re.search(pat, q):
                dimension = dim
                break
        explicit = metric is not None
        if metric is None:
            # Only assume "revenue" when the question clearly asks for a ranking/breakdown.
            cue = re.search(r"\b(by|per|each|top|best|biggest|largest|ranking|rank|"
                            r"breakdown|split)\b", q)
            if dimension is None or not (cue or DIMENSIONS[dimension][3]):
                return None
            metric = "revenue"
        if metric == "orders" and dimension == "customer" and re.search(r"\bspen[dt]|revenue", q):
            metric = "revenue"

        plan = Plan(metric=metric, dimension=dimension, explicit_metric=explicit)

        year = re.search(r"\b(20[0-9]{2})\b", q)
        if year:
            plan.year = year.group(1)
        month = re.search(r"\b(" + "|".join(sorted(MONTHS, key=len, reverse=True)) +
                          r")\b(?:\s+(?:of\s+)?(20[0-9]{2}))?", q)
        has_context = month and (
            month.group(2) or re.search(r"\b(in|during|for)\s+" + month.group(1), q))
        # "may" is also a common word: only a month with a year or after "in".
        if has_context and (month.group(1) != "may" or month.group(2)
                            or re.search(r"\bin may\b", q)):
            plan.month = MONTHS[month.group(1)]
            if month.group(2):
                plan.year = month.group(2)
        if plan.dimension in ("month", "year") and plan.month and not plan.year:
            plan.month = None  # "revenue by month in march" is ambiguous; keep the trend

        raw = " " + question + " "
        for state in self.vocab.states:
            if re.search(rf"(?<![A-Za-z]){re.escape(state)}(?![A-Za-z])", raw):
                plan.state = state
                break
        for city in sorted(self.vocab.cities, key=len, reverse=True):
            if re.search(rf"\b{re.escape(_norm(city))}\b", q):
                plan.city = city
                break
        for category in sorted(self.vocab.categories, key=len, reverse=True):
            name = _norm(category)
            singular = name[:-1] if name.endswith("s") else name
            if re.search(rf"\b({re.escape(name)}|{re.escape(singular)})\b", q):
                if plan.dimension != "category":
                    plan.category = category
                break
        if plan.dimension == "state":
            plan.state = None
        if plan.dimension == "city":
            plan.city = None

        for word, status in STATUS_WORDS.items():
            if re.search(rf"\b{word}\b", q) and plan.dimension != "status":
                plan.status = status
                break
        if plan.metric in ("delivery_days", "late_rate") and plan.status in ("delivered", None):
            plan.status = None  # those metrics always use delivered orders

        top = re.search(r"\b(?:top|best|worst|bottom|lowest|highest|first|least)\s+(\d{1,3})\b",
                        q) or re.search(r"\b(\d{1,3})\s+(?:best|top|most|biggest|largest|"
                                        r"highest|lowest|worst)\b", q)
        if top and plan.dimension:
            plan.limit = max(1, min(int(top.group(1)), 100))
        if re.search(r"\b(lowest|least|worst|bottom|fewest|smallest|slowest)\b", q):
            plan.ascending = True
        if plan.metric in ("delivery_days", "late_rate") and re.search(r"\b(fastest|best)\b", q):
            plan.ascending = True

        if role is not None and plan.dimension == "customer" and not role.view_pii:
            plan.use_customer_id = True
        return plan


# ---------------------------------------------------------------- answer text

def format_value(value, kind: str) -> str:
    if value is None:
        return "no data"
    if kind == "money":
        return f"R$ {value:,.2f}"
    if kind == "count":
        return f"{int(value):,}"
    if kind == "percent":
        return f"{value:.1f}%"
    if kind == "days":
        return f"{value:.1f} days"
    if kind == "score":
        return f"{value:.2f} / 5"
    return str(value)


METRIC_LABELS = {
    "revenue": "Revenue", "freight": "Freight charged", "aov": "Average order value",
    "orders": "Orders", "items_sold": "Items sold", "customers": "Customers",
    "avg_review": "Average review score", "delivery_days": "Average delivery time",
    "late_rate": "Late deliveries",
}


def describe_filters(plan: Plan) -> str:
    parts = []
    if plan.category:
        parts.append(f"category {plan.category}")
    if plan.city:
        parts.append(plan.city)
    if plan.state:
        parts.append(f"state {plan.state}")
    if plan.status:
        parts.append(f"{plan.status} orders")
    if plan.year and plan.month:
        parts.append(f"{plan.year}-{plan.month:02d}")
    elif plan.year:
        parts.append(plan.year)
    elif plan.month:
        parts.append(f"{MONTH_NAMES[plan.month]} (all years)")
    return f" ({', '.join(parts)})" if parts else ""


def summarize(plan: Plan, columns: list[str], rows: list[list]) -> str:
    label = METRIC_LABELS[plan.metric]
    if plan.dimension == "payment" and plan.metric in ("revenue", "aov"):
        label = "Amount paid"
    filters = describe_filters(plan)
    if not rows:
        return f"No matching data found{filters}."
    kind = plan.kind
    if not plan.dimension:
        return f"{label}{filters}: {format_value(rows[0][0], kind)}."

    values = [(r[0], r[1]) for r in rows if r[1] is not None]
    if not values:
        return f"No matching data found{filters}."
    dim_label = DIMENSIONS[plan.dimension][1].replace("_", " ")
    if plan.dimension == "customer" and plan.use_customer_id:
        dim_label = "customer ID"
    if plan.is_time and plan.limit is None:
        first, last = values[0], values[-1]
        peak = max(values, key=lambda v: v[1])
        low = min(values, key=lambda v: v[1])
        return (f"{label} by {dim_label}{filters}, {len(values)} periods from {first[0]} to "
                f"{last[0]}. Highest: {peak[0]} ({format_value(peak[1], kind)}); lowest: "
                f"{low[0]} ({format_value(low[1], kind)}).")
    head = values[0]
    word = "Lowest" if plan.ascending else "Highest"
    text = (f"{label} by {dim_label}{filters}: {word} is {head[0]} with "
            f"{format_value(head[1], kind)}")
    if len(values) > 1:
        tail = values[-1]
        text += (f"; {len(values)} rows shown, the last being {tail[0]} "
                 f"({format_value(tail[1], kind)})")
    return text + "."
