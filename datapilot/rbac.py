"""Roles and what each one may see.

Every role lists the tables it can read, and per table either "*" (all columns) or the
exact columns allowed. Document access uses the same role names: each document says
which roles may read it.
"""

from __future__ import annotations

from dataclasses import dataclass, field

ALL = "*"

# Customer columns that identify a person. Only roles with view_pii may read them.
PII_COLUMNS = {"customers": {"name", "email", "phone"}}

_CUSTOMER_NON_PII = ("customer_id", "city", "state", "signup_date")


@dataclass(frozen=True)
class Role:
    name: str
    description: str
    tables: dict[str, tuple[str, ...] | str]
    view_pii: bool = False
    manage: bool = False  # upload documents, see usage of everyone
    examples: tuple[str, ...] = field(default=())

    def can_read_table(self, table: str) -> bool:
        return table.lower() in self.tables

    def can_read_column(self, table: str, column: str) -> bool:
        allowed = self.tables.get(table.lower())
        if allowed is None:
            return False
        if allowed == ALL or not column:
            return True
        return column.lower() in allowed

    def visible_columns(self, table: str, all_columns: list[str]) -> list[str]:
        return [c for c in all_columns if self.can_read_column(table, c)]


ROLES: dict[str, Role] = {
    "admin": Role(
        name="admin",
        description="Full access to all data and documents; manages documents and users.",
        tables={t: ALL for t in ("customers", "sellers", "products", "orders",
                                 "order_items", "payments", "reviews")},
        view_pii=True,
        manage=True,
        examples=("Top 5 customers by revenue", "Revenue by seller",
                  "What is the seller commission?"),
    ),
    "analyst": Role(
        name="analyst",
        description="All business data, but customer names, emails and phones are hidden.",
        tables={
            "customers": _CUSTOMER_NON_PII,
            "sellers": ALL, "products": ALL, "orders": ALL,
            "order_items": ALL, "payments": ALL, "reviews": ALL,
        },
        examples=("Revenue by month in 2025", "Average delivery time by state",
                  "Late delivery rate"),
    ),
    "support": Role(
        name="support",
        description="Customer service: customers (with contact details), orders, payments "
                    "and reviews.",
        tables={
            "customers": ALL, "orders": ALL, "order_items": ALL,
            "products": ALL, "payments": ALL, "reviews": ALL,
        },
        view_pii=True,
        examples=("How many orders by status?", "Can a customer return an opened item?"),
    ),
    "marketing": Role(
        name="marketing",
        description="Products, orders and reviews; customer location only; no payments or sellers.",
        tables={
            "customers": _CUSTOMER_NON_PII,
            "products": ALL, "orders": ALL, "order_items": ALL, "reviews": ALL,
        },
        examples=("Revenue by category", "Average review score by category", "Q4 campaign plan"),
    ),
}


def get_role(name: str) -> Role:
    try:
        return ROLES[name]
    except KeyError:
        raise ValueError(f"Unknown role {name!r}. Valid roles: {', '.join(ROLES)}") from None
