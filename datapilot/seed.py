"""Generate a realistic sample marketplace database (fully synthetic, no real people).

The same seed always produces the same data, so tests and evaluations are repeatable.
"""

from __future__ import annotations

import random
from datetime import date, datetime, timedelta
from pathlib import Path

from .db import connect_rw, create_schema

CITIES = {
    "SP": ["Sao Paulo", "Campinas", "Santos", "Sorocaba"],
    "RJ": ["Rio de Janeiro", "Niteroi", "Petropolis"],
    "MG": ["Belo Horizonte", "Uberlandia", "Juiz de Fora"],
    "RS": ["Porto Alegre", "Caxias do Sul"],
    "PR": ["Curitiba", "Londrina"],
    "BA": ["Salvador", "Feira de Santana"],
    "SC": ["Florianopolis", "Joinville"],
    "PE": ["Recife", "Olinda"],
    "CE": ["Fortaleza"],
    "DF": ["Brasilia"],
}
# Bigger states get more customers; far states get slower deliveries.
STATE_WEIGHT = {"SP": 40, "RJ": 14, "MG": 12, "RS": 6, "PR": 6, "BA": 5, "SC": 5,
                "PE": 4, "CE": 4, "DF": 4}
STATE_EXTRA_DAYS = {"SP": 0, "RJ": 2, "MG": 2, "PR": 3, "SC": 3, "RS": 4, "DF": 5,
                    "BA": 7, "PE": 8, "CE": 9}

CATEGORIES = {
    "electronics": (["Wireless Earbuds", "Smart Watch", "Bluetooth Speaker", "USB-C Charger",
                     "Power Bank", "Webcam HD", "Gaming Mouse", "Mechanical Keyboard"], 40, 450),
    "home_decor": (["Ceramic Vase", "Wall Clock", "Table Lamp", "Photo Frame Set",
                    "Throw Pillow", "Scented Candle"], 15, 160),
    "furniture": (["Office Chair", "Bookshelf", "Coffee Table", "Bedside Table",
                   "Shoe Rack"], 90, 900),
    "health_beauty": (["Face Serum", "Hair Dryer", "Electric Toothbrush", "Body Lotion",
                       "Perfume 100ml", "Vitamin C Pack"], 12, 220),
    "sports_leisure": (["Yoga Mat", "Dumbbell Pair", "Running Shoes", "Water Bottle",
                        "Bike Helmet", "Resistance Bands"], 20, 380),
    "toys": (["Building Blocks", "Puzzle 1000pc", "Remote Control Car", "Plush Bear",
              "Board Game"], 15, 260),
    "kitchen": (["Air Fryer", "Knife Set", "Blender", "Coffee Maker", "Non-stick Pan",
                 "Food Containers"], 25, 520),
    "books": (["Cookbook", "Novel Bestseller", "Kids Storybook", "Business Book",
               "Language Course"], 10, 90),
}

FIRST = ["Ana", "Bruno", "Carla", "Diego", "Elisa", "Felipe", "Gabriela", "Hugo", "Isabela",
         "Joao", "Karina", "Lucas", "Mariana", "Nicolas", "Olivia", "Pedro", "Rafaela",
         "Samuel", "Tatiana", "Vitor", "Yasmin", "Leonardo", "Beatriz", "Thiago"]
LAST = ["Silva", "Santos", "Oliveira", "Souza", "Lima", "Pereira", "Costa", "Ferreira",
        "Almeida", "Ribeiro", "Carvalho", "Gomes", "Martins", "Rocha", "Barbosa"]
SELLER_WORDS = ["Prime", "Casa", "Mega", "Top", "Nova", "Bella", "Super", "Rapid", "Vida",
                "Sol"]
SELLER_KINDS = ["Store", "Shop", "Outlet", "Market", "Express", "Emporium"]

GOOD_COMMENTS = ["Arrived early, great quality.", "Exactly as described.",
                 "Very happy with this purchase.", "Fast delivery, recommend the seller."]
OK_COMMENTS = ["Product is fine, packaging could be better.", "Took a while but arrived OK."]
BAD_COMMENTS = ["Delivery was very late.", "Item arrived damaged.",
                "Not what I expected, requesting a refund.", "Never received tracking updates."]

START = date(2024, 1, 1)
END = date(2025, 12, 31)


def _weighted_state(rng: random.Random) -> str:
    states, weights = list(STATE_WEIGHT), list(STATE_WEIGHT.values())
    return rng.choices(states, weights=weights, k=1)[0]


def _seasonal_weight(d: date) -> float:
    # Growth over time plus a November/December peak (Black Friday, Christmas).
    growth = 1.0 + 0.6 * ((d - START).days / (END - START).days)
    peak = {11: 1.8, 12: 1.5, 5: 1.15}.get(d.month, 1.0)
    return growth * peak


def generate(db_path: Path, *, orders: int = 3000, seed: int = 42,
             overwrite: bool = True) -> dict[str, int]:
    """Create the sample database at `db_path`. Returns row counts per table."""
    if db_path.exists():
        if not overwrite:
            raise FileExistsError(f"{db_path} already exists")
        db_path.unlink()
    rng = random.Random(seed)
    conn = connect_rw(db_path)
    try:
        create_schema(conn)

        customers = []
        for i in range(1, max(50, orders // 4) + 1):
            first, last = rng.choice(FIRST), rng.choice(LAST)
            state = _weighted_state(rng)
            signup = START - timedelta(days=rng.randint(0, 400)) + timedelta(
                days=rng.randint(0, 600))
            customers.append((
                f"C{i:05d}", f"{first} {last}",
                f"{first}.{last}{i}@example.com".lower(),
                f"+55 {rng.randint(11, 99)} 9{rng.randint(1000, 9999)}-{rng.randint(1000, 9999)}",
                rng.choice(CITIES[state]), state, signup.isoformat(),
            ))
        conn.executemany("INSERT INTO customers VALUES (?,?,?,?,?,?,?)", customers)

        sellers = []
        used_names: set[str] = set()
        for i in range(1, 41):
            while True:
                name = f"{rng.choice(SELLER_WORDS)} {rng.choice(SELLER_KINDS)}"
                if name not in used_names:
                    used_names.add(name)
                    break
            state = rng.choices(["SP", "RJ", "MG", "PR", "SC"], weights=[50, 15, 15, 10, 10])[0]
            sellers.append((f"S{i:03d}", name, rng.choice(CITIES[state]), state))
        conn.executemany("INSERT INTO sellers VALUES (?,?,?,?)", sellers)

        products = []
        n = 0
        for category, (names, low, high) in CATEGORIES.items():
            for base in names:
                for variant in ("", " Plus", " Pro")[: rng.randint(1, 3)]:
                    n += 1
                    products.append((f"P{n:04d}", base + variant, category,
                                     round(rng.uniform(low, high), 2)))
        conn.executemany("INSERT INTO products VALUES (?,?,?,?)", products)
        # Each product is sold by 1-3 sellers.
        product_sellers = {p[0]: rng.sample(sellers, rng.randint(1, 3)) for p in products}
        popularity = [rng.paretovariate(1.6) for _ in products]

        all_days = [START + timedelta(days=d) for d in range((END - START).days + 1)]
        day_weights = [_seasonal_weight(d) for d in all_days]
        customer_state = {c[0]: c[5] for c in customers}
        today = datetime(2026, 1, 5)

        order_rows, item_rows, payment_rows, review_rows = [], [], [], []
        for i in range(1, orders + 1):
            order_id = f"O{i:06d}"
            customer = rng.choice(customers)[0]
            day = rng.choices(all_days, weights=day_weights, k=1)[0]
            purchased = datetime(day.year, day.month, day.day,
                                 rng.randint(7, 23), rng.randint(0, 59), rng.randint(0, 59))
            extra = STATE_EXTRA_DAYS[customer_state[customer]]
            estimated = purchased + timedelta(days=10 + extra)
            actual_days = max(1, int(rng.gauss(6 + extra, 3)))
            if day.month in (11, 12):  # peak season slows logistics
                actual_days += rng.randint(0, 4)
            delivered = purchased + timedelta(days=actual_days, hours=rng.randint(0, 20))

            roll = rng.random()
            if roll < 0.03:
                status, delivered_at = "canceled", None
            elif delivered > today:
                status, delivered_at = "shipped", None
            elif roll < 0.035:
                status, delivered_at = "processing", None
            else:
                status, delivered_at = "delivered", delivered

            order_rows.append((order_id, customer, status, purchased.isoformat(sep=" "),
                               delivered_at.isoformat(sep=" ") if delivered_at else None,
                               estimated.date().isoformat()))

            total = 0.0
            for item_no in range(1, rng.choices([1, 2, 3], weights=[75, 20, 5])[0] + 1):
                product = rng.choices(products, weights=popularity, k=1)[0]
                seller = rng.choice(product_sellers[product[0]])
                price = round(product[3] * rng.uniform(0.9, 1.1), 2)
                freight = round(8 + extra * 1.8 + rng.uniform(0, 12), 2)
                item_rows.append((order_id, item_no, product[0], seller[0], price, freight))
                total += price + freight
            total = round(total, 2)

            method = rng.choices(["credit_card", "boleto", "debit_card", "voucher"],
                                 weights=[74, 19, 2, 5])[0]
            if method == "voucher" and total > 60 and rng.random() < 0.7:
                voucher = round(min(total * 0.3, rng.uniform(10, 50)), 2)
                payment_rows.append((order_id, 1, "voucher", 1, voucher))
                payment_rows.append((order_id, 2, "credit_card", rng.randint(1, 6),
                                     round(total - voucher, 2)))
            else:
                installments = (rng.choice([1, 1, 2, 3, 4, 6, 8, 10])
                                if method == "credit_card" else 1)
                payment_rows.append((order_id, 1, method, installments, total))

            if status == "delivered" and rng.random() < 0.92:
                late = delivered_at.date() > estimated.date()
                if late:
                    score = rng.choices([1, 2, 3, 4, 5], weights=[35, 20, 20, 15, 10])[0]
                else:
                    score = rng.choices([1, 2, 3, 4, 5], weights=[3, 3, 9, 30, 55])[0]
                comment = None
                if rng.random() < 0.45:
                    pool = (BAD_COMMENTS if score <= 2
                            else OK_COMMENTS if score == 3 else GOOD_COMMENTS)
                    comment = rng.choice(pool)
                reviewed = delivered_at + timedelta(days=rng.randint(0, 5))
                review_rows.append((f"R{i:06d}", order_id, score, comment,
                                    reviewed.date().isoformat()))

        conn.executemany("INSERT INTO orders VALUES (?,?,?,?,?,?)", order_rows)
        conn.executemany("INSERT INTO order_items VALUES (?,?,?,?,?,?)", item_rows)
        conn.executemany("INSERT INTO payments VALUES (?,?,?,?,?)", payment_rows)
        conn.executemany("INSERT INTO reviews VALUES (?,?,?,?,?)", review_rows)
        conn.commit()
        return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in (
            "customers", "sellers", "products", "orders", "order_items", "payments", "reviews")}
    finally:
        conn.close()


def write_monthly_reports(db_path: Path, out_dir: Path, *, months: int = 6) -> list[Path]:
    """Write short management reports for the most recent months as Markdown documents.

    They become searchable documents for analysts and admins.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("report_*.md"):
        old.unlink()
    conn = connect_rw(db_path)
    written: list[Path] = []
    try:
        latest = [r[0] for r in conn.execute(
            "SELECT DISTINCT strftime('%Y-%m', purchased_at) AS m FROM orders "
            "ORDER BY m DESC LIMIT ?", (months,))]
        for month in sorted(latest):
            revenue, n_orders = conn.execute(
                "SELECT ROUND(SUM(oi.price), 2), COUNT(DISTINCT o.order_id) FROM orders o "
                "JOIN order_items oi ON oi.order_id = o.order_id "
                "WHERE o.status <> 'canceled' AND strftime('%Y-%m', o.purchased_at) = ?",
                (month,)).fetchone()
            top_cat = conn.execute(
                "SELECT p.category, ROUND(SUM(oi.price), 2) AS r FROM orders o "
                "JOIN order_items oi ON oi.order_id = o.order_id "
                "JOIN products p ON p.product_id = oi.product_id "
                "WHERE o.status <> 'canceled' AND strftime('%Y-%m', o.purchased_at) = ? "
                "GROUP BY p.category ORDER BY r DESC LIMIT 3", (month,)).fetchall()
            late_rate, avg_days = conn.execute(
                "SELECT ROUND(100.0 * AVG(CASE WHEN date(delivered_at) > estimated_delivery "
                "THEN 1 ELSE 0 END), 1), ROUND(AVG(julianday(delivered_at) - "
                "julianday(purchased_at)), 1) FROM orders WHERE status = 'delivered' "
                "AND strftime('%Y-%m', purchased_at) = ?", (month,)).fetchone()
            avg_score = conn.execute(
                "SELECT ROUND(AVG(r.score), 2) FROM reviews r JOIN orders o "
                "ON o.order_id = r.order_id WHERE strftime('%Y-%m', o.purchased_at) = ?",
                (month,)).fetchone()[0]
            cats = ", ".join(f"{c} (R$ {v:,.2f})" for c, v in top_cat) or "no sales"
            text = (
                f"---\ntitle: Monthly Business Report {month}\nroles: [admin, analyst]\n---\n\n"
                f"# Monthly Business Report {month}\n\n"
                f"## Sales\n\nIn {month} the marketplace sold R$ {revenue or 0:,.2f} across "
                f"{n_orders} orders (canceled orders excluded). The top categories were {cats}.\n\n"
                f"## Delivery\n\nAverage delivery time in {month} was {avg_days or 0} days and "
                f"{late_rate or 0}% of delivered orders arrived after the estimated date.\n\n"
                f"## Customer satisfaction\n\nThe average review score for orders placed in "
                f"{month} was {avg_score or 0} out of 5.\n"
            )
            path = out_dir / f"report_{month}.md"
            path.write_text(text, encoding="utf-8")
            written.append(path)
    finally:
        conn.close()
    return written
