import csv

import pytest

from datapilot.evaluation import run_evaluation
from datapilot.olist_import import FILES, TRANSLATION_FILE, import_olist


def write_csv(path, header, rows):
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)


def test_olist_import(tmp_path):
    d = tmp_path / "olist"
    d.mkdir()
    write_csv(d / FILES["customers"], ["customer_id", "customer_unique_id",
              "customer_zip_code_prefix", "customer_city", "customer_state"],
              [["c1", "u1", "01000", "sao paulo", "sp"]])
    write_csv(d / FILES["sellers"], ["seller_id", "seller_zip_code_prefix", "seller_city",
              "seller_state"], [["s1abcdefgh", "02000", "campinas", "SP"]])
    write_csv(d / FILES["products"], ["product_id", "product_category_name"],
              [["p1", "beleza_saude"], ["p2", ""]])
    write_csv(d / TRANSLATION_FILE, ["product_category_name", "product_category_name_english"],
              [["beleza_saude", "health_beauty"]])
    write_csv(d / FILES["orders"], ["order_id", "customer_id", "order_status",
              "order_purchase_timestamp", "order_approved_at", "order_delivered_carrier_date",
              "order_delivered_customer_date", "order_estimated_delivery_date"],
              [["o1", "c1", "delivered", "2018-01-02 10:00:00", "", "",
                "2018-01-08 12:00:00", "2018-01-15 00:00:00"],
               ["o2", "c1", "unavailable", "2018-02-02 10:00:00", "", "", "", ""]])
    write_csv(d / FILES["order_items"], ["order_id", "order_item_id", "product_id", "seller_id",
              "shipping_limit_date", "price", "freight_value"],
              [["o1", "1", "p1", "s1abcdefgh", "", "59.90", "12.50"],
               ["o2", "1", "p2", "s1abcdefgh", "", "10", "5"]])
    write_csv(d / FILES["payments"], ["order_id", "payment_sequential", "payment_type",
              "payment_installments", "payment_value"],
              [["o1", "1", "credit_card", "3", "72.40"], ["o2", "1", "not_defined", "0", "15"]])
    write_csv(d / FILES["reviews"], ["review_id", "order_id", "review_score",
              "review_comment_title", "review_comment_message", "review_creation_date",
              "review_answer_timestamp"],
              [["r1", "o1", "5", "", "otimo", "2018-01-09 00:00:00", ""],
               ["r1", "o1", "4", "", "duplicate id", "2018-01-10 00:00:00", ""]])

    counts = import_olist(d, tmp_path / "olist.db")
    assert counts == {"customers": 1, "sellers": 1, "products": 2, "orders": 2,
                      "order_items": 2, "payments": 2, "reviews": 1}

    import sqlite3
    conn = sqlite3.connect(tmp_path / "olist.db")
    assert conn.execute("SELECT category FROM products ORDER BY product_id").fetchall() == \
        [("health_beauty",), ("unknown",)]
    assert conn.execute("SELECT status FROM orders WHERE order_id='o2'").fetchone()[0] == "canceled"
    assert conn.execute("SELECT estimated_delivery FROM orders WHERE order_id='o1'"
                        ).fetchone()[0] == "2018-01-15"
    conn.close()


def test_olist_import_reports_missing_files(tmp_path):
    with pytest.raises(FileNotFoundError, match="Missing Olist files"):
        import_olist(tmp_path, tmp_path / "x.db")


def test_evaluation_set_passes(data_dir):
    report = run_evaluation()
    assert report.score == 1.0, report.text()
