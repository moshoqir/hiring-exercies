"""Stores orders and customer credit in a SQLite file (see config.orders_db)."""

import sqlite3

from app import clock, config

MAX_CREDIT_CENTS = 2500  # a customer never holds more than 25.00 of shop credit


class CreditLimitExceeded(Exception):
    pass


def connect():
    connection = sqlite3.connect(config.orders_db())
    connection.row_factory = sqlite3.Row
    return connection


def init():
    """Create the tables if they are not there yet."""
    connection = connect()
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS orders (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            customer_id       TEXT NOT NULL,
            request_id        TEXT NOT NULL,
            status            TEXT NOT NULL,      -- 'confirmed' or 'cancelled'
            provider_order_id TEXT NOT NULL,
            total             REAL NOT NULL,      -- what the order costs
            charged           REAL NOT NULL,      -- what the customer has paid for it
            created_at        TEXT NOT NULL       -- 2026-11-03T14:02:11Z
        );
        CREATE TABLE IF NOT EXISTS order_lines (
            order_id   INTEGER NOT NULL REFERENCES orders (id),
            sku        TEXT NOT NULL,
            quantity   INTEGER NOT NULL,
            unit_price REAL NOT NULL,
            line_total REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS credits (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            customer_id TEXT NOT NULL,
            amount      REAL NOT NULL,
            note        TEXT NOT NULL,
            created_at  TEXT NOT NULL
        );
        """
    )
    # Order numbers start at 1001.
    if connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0:
        connection.execute("DELETE FROM sqlite_sequence WHERE name = 'orders'")
        connection.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('orders', 1000)")
    connection.commit()
    connection.close()


# --- Orders ----------------------------------------------------------------------

def save_order(customer_id, request_id, provider_order_id, lines, total):
    """Insert a confirmed order with its lines and return its id."""
    connection = connect()
    cursor = connection.execute(
        "INSERT INTO orders (customer_id, request_id, status, provider_order_id, total, charged, created_at)"
        " VALUES (?, ?, 'confirmed', ?, ?, ?, ?)",
        (customer_id, request_id, provider_order_id, total, total, clock.timestamp()),
    )
    order_id = cursor.lastrowid
    for line in lines:
        connection.execute(
            "INSERT INTO order_lines (order_id, sku, quantity, unit_price, line_total) VALUES (?, ?, ?, ?, ?)",
            (order_id, line["sku"], line["quantity"], line["unit_price"], line["line_total"]),
        )
    connection.commit()
    connection.close()
    return order_id


def get_order(order_id):
    """The order with this id, or None."""
    connection = connect()
    row = connection.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    order = to_order(connection, row)
    connection.close()
    return order


def find_order(customer_id, request_id):
    """The order this customer already made with this request_id, or None."""
    connection = connect()
    row = connection.execute(
        "SELECT * FROM orders WHERE customer_id = ? AND request_id = ?",
        (customer_id, request_id),
    ).fetchone()
    order = to_order(connection, row)
    connection.close()
    return order


def orders_of_customer(customer_id):
    """All of a customer's orders, oldest first."""
    connection = connect()
    rows = connection.execute(
        "SELECT * FROM orders WHERE customer_id = ? ORDER BY id", (customer_id,)
    ).fetchall()
    orders = [to_order(connection, row) for row in rows]
    connection.close()
    return orders


def orders_on(date):
    """The confirmed orders placed on a date (text like 2026-11-03), oldest first. Cancelled ones are left out."""
    connection = connect()
    rows = connection.execute(
        "SELECT * FROM orders WHERE substr(created_at, 1, 10) = ? AND status = 'confirmed' ORDER BY id", (date,)
    ).fetchall()
    orders = [to_order(connection, row) for row in rows]
    connection.close()
    return orders


def mark_cancelled(order_id):
    """The order is cancelled and the customer has their money back."""
    connection = connect()
    connection.execute("UPDATE orders SET status = 'cancelled', charged = 0 WHERE id = ?", (order_id,))
    connection.commit()
    connection.close()


def to_order(connection, row):
    if row is None:
        return None
    lines = connection.execute(
        "SELECT sku, quantity, unit_price, line_total FROM order_lines WHERE order_id = ? ORDER BY rowid",
        (row["id"],),
    ).fetchall()
    return {
        "order_id": row["id"],
        "customer_id": row["customer_id"],
        "request_id": row["request_id"],
        "status": row["status"],
        "provider_order_id": row["provider_order_id"],
        "created_at": row["created_at"],
        "lines": [dict(line) for line in lines],
        "total": row["total"],
        "charged": row["charged"],
    }


# --- Customer credit ---------------------------------------------------------------

def add_credit(customer_id, amount, note):
    """Give a customer credit to spend in the shop. Returns the new balance.

    Raises CreditLimitExceeded, and stores nothing, if the customer would end up with more than 25.00.
    Taking back credit (a negative amount) is never refused.
    """
    amount_cents = round(amount * 100)  # money is added up in whole cents, not floats
    connection = connect()
    connection.isolation_level = None  # we start and end the transaction ourselves, below
    try:
        # BEGIN IMMEDIATE takes the write lock now. Two requests for the same customer can then not both
        # read the old balance and both add to it: the second waits here until the first has committed.
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM credits WHERE customer_id = ?", (customer_id,)
        ).fetchone()
        new_balance_cents = round(row[0] * 100) + amount_cents
        if amount_cents > 0 and new_balance_cents > MAX_CREDIT_CENTS:
            raise CreditLimitExceeded()
        connection.execute(
            "INSERT INTO credits (customer_id, amount, note, created_at) VALUES (?, ?, ?, ?)",
            (customer_id, amount_cents / 100, note, clock.timestamp()),
        )
        connection.execute("COMMIT")
        return new_balance_cents / 100
    finally:
        connection.close()  # closing with the transaction still open rolls it back


def credit_balance(customer_id):
    connection = connect()
    row = connection.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM credits WHERE customer_id = ?", (customer_id,)
    ).fetchone()
    connection.close()
    return round(row[0], 2)