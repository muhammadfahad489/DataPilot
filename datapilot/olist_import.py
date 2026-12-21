"""Load the public Olist Brazilian e-commerce dataset (Kaggle) into DataPilot's schema.

Download it from https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce, unzip the
CSV files into one folder and run:  python -m datapilot import-olist <folder>

Olist has no customer or seller names, emails or phones, so those columns stay empty.
"""

from __future__ import annotations

import csv
from collections.abc import Iterator
from pathlib import Path

from .db import connect_rw, create_schema

FILES = {
    "customers": "olist_customers_dataset.csv",
    "sellers": "olist_sellers_dataset.csv",
    "products": "olist_products_dataset.csv",
    "orders": "olist_orders_dataset.csv",
    "order_items": "olist_order_items_dataset.csv",
    "payments": "olist_order_payments_dataset.csv",
    "reviews": "olist_order_reviews_dataset.csv",
}
TRANSLATION_FILE = "product_category_name_translation.csv"

_STATUS_MAP = {
    "delivered": "delivered", "shipped": "shipped", "canceled": "canceled",
    "unavailable": "canceled", "invoiced": "processing", "processing": "processing",
    "created": "processing", "approved": "processing",
}


def _rows(path: Path) -> Iterator[dict[str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as fh:
        yield from csv.DictReader(fh)


def _num(value: str, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _none(value: str | None) -> str | None:
    return value.strip() if value and value.strip() else None


def import_olist(csv_dir: Path, db_path: Path, *, overwrite: bool = True) -> dict[str, int]:
    """Import the Olist CSVs from `csv_dir` into a new database at `db_path`."""
    csv_dir = Path(csv_dir)
    missing = [f for f in FILES.values() if not (csv_dir / f).exists()]
    if missing:
        raise FileNotFoundError(f"Missing Olist files in {csv_dir}: {', '.join(missing)}")
    if db_path.exists():
        if not overwrite:
            raise FileExistsError(f"{db_path} already exists")
        db_path.unlink()

    translation: dict[str, str] = {}
    if (csv_dir / TRANSLATION_FILE).exists():
        for row in _rows(csv_dir / TRANSLATION_FILE):
            translation[row["product_category_name"]] = row["product_category_name_english"]

    conn = connect_rw(db_path)
    try:
        conn.execute("PRAGMA foreign_keys = OFF")  # Olist has a few orphan rows
        create_schema(conn)
        conn.executemany(
            "INSERT OR IGNORE INTO customers VALUES (?,?,?,?,?,?,?)",
            ((r["customer_id"], None, None, None, r["customer_city"].title(),
              r["customer_state"].upper(), None) for r in _rows(csv_dir / FILES["customers"])))
        conn.executemany(
            "INSERT OR IGNORE INTO sellers VALUES (?,?,?,?)",
            ((r["seller_id"], f"Seller {r['seller_id'][:8]}", r["seller_city"].title(),
              r["seller_state"].upper()) for r in _rows(csv_dir / FILES["sellers"])))

        def products() -> Iterator[tuple]:
            for r in _rows(csv_dir / FILES["products"]):
                raw = _none(r.get("product_category_name")) or "unknown"
                category = translation.get(raw, raw)
                yield (r["product_id"], f"{category} item {r['product_id'][:6]}", category, None)

        conn.executemany("INSERT OR IGNORE INTO products VALUES (?,?,?,?)", products())
        conn.executemany(
            "INSERT OR IGNORE INTO orders VALUES (?,?,?,?,?,?)",
            ((r["order_id"], r["customer_id"],
              _STATUS_MAP.get(r["order_status"], "processing"),
              r["order_purchase_timestamp"],
              _none(r["order_delivered_customer_date"]),
              (_none(r["order_estimated_delivery_date"]) or "")[:10] or None)
             for r in _rows(csv_dir / FILES["orders"])))
        conn.executemany(
            "INSERT OR IGNORE INTO order_items VALUES (?,?,?,?,?,?)",
            ((r["order_id"], int(r["order_item_id"]), r["product_id"], r["seller_id"],
              _num(r["price"]), _num(r["freight_value"]))
             for r in _rows(csv_dir / FILES["order_items"])))
        conn.executemany(
            "INSERT OR IGNORE INTO payments VALUES (?,?,?,?,?)",
            ((r["order_id"], int(r["payment_sequential"]),
              r["payment_type"] if r["payment_type"] != "not_defined" else "other",
              max(1, int(_num(r["payment_installments"], 1))), _num(r["payment_value"]))
             for r in _rows(csv_dir / FILES["payments"])))
        conn.executemany(
            "INSERT OR IGNORE INTO reviews VALUES (?,?,?,?,?)",
            ((r["review_id"], r["order_id"], int(_num(r["review_score"], 3)),
              _none(r.get("review_comment_message")),
              (r.get("review_creation_date") or "")[:10] or None)
             for r in _rows(csv_dir / FILES["reviews"])))
        conn.commit()
        return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in FILES}
    finally:
        conn.close()
