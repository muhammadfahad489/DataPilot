-- DataPilot shop database (an online marketplace: customers buy products from many sellers).

CREATE TABLE IF NOT EXISTS customers (
    customer_id  TEXT PRIMARY KEY,
    name         TEXT,
    email        TEXT,
    phone        TEXT,
    city         TEXT NOT NULL,
    state        TEXT NOT NULL,
    signup_date  TEXT
);

CREATE TABLE IF NOT EXISTS sellers (
    seller_id  TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    city       TEXT NOT NULL,
    state      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS products (
    product_id  TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    category    TEXT NOT NULL,
    list_price  REAL
);

CREATE TABLE IF NOT EXISTS orders (
    order_id            TEXT PRIMARY KEY,
    customer_id         TEXT NOT NULL REFERENCES customers(customer_id),
    status              TEXT NOT NULL,      -- delivered, shipped, processing, canceled
    purchased_at        TEXT NOT NULL,      -- ISO timestamp
    delivered_at        TEXT,               -- NULL until delivered
    estimated_delivery  TEXT
);

CREATE TABLE IF NOT EXISTS order_items (
    order_id    TEXT NOT NULL REFERENCES orders(order_id),
    item_no     INTEGER NOT NULL,
    product_id  TEXT NOT NULL REFERENCES products(product_id),
    seller_id   TEXT NOT NULL REFERENCES sellers(seller_id),
    price       REAL NOT NULL,
    freight     REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (order_id, item_no)
);

CREATE TABLE IF NOT EXISTS payments (
    order_id      TEXT NOT NULL REFERENCES orders(order_id),
    seq           INTEGER NOT NULL,
    method        TEXT NOT NULL,           -- credit_card, boleto, voucher, debit_card
    installments  INTEGER NOT NULL DEFAULT 1,
    amount        REAL NOT NULL,
    PRIMARY KEY (order_id, seq)
);

CREATE TABLE IF NOT EXISTS reviews (
    review_id   TEXT PRIMARY KEY,
    order_id    TEXT NOT NULL REFERENCES orders(order_id),
    score       INTEGER NOT NULL CHECK (score BETWEEN 1 AND 5),
    comment     TEXT,
    created_at  TEXT
);

CREATE INDEX IF NOT EXISTS idx_orders_customer ON orders(customer_id);
CREATE INDEX IF NOT EXISTS idx_orders_purchased ON orders(purchased_at);
CREATE INDEX IF NOT EXISTS idx_items_product ON order_items(product_id);
CREATE INDEX IF NOT EXISTS idx_items_seller ON order_items(seller_id);
CREATE INDEX IF NOT EXISTS idx_payments_order ON payments(order_id);
CREATE INDEX IF NOT EXISTS idx_reviews_order ON reviews(order_id);
