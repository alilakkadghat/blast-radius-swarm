"""SQLite relational DB helper and seed data for the sample storefront app."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent
SCHEMA_PATH = BACKEND_DIR / "schema.sql"
DEFAULT_DB_PATH = BACKEND_DIR / "store.db"


def get_db_path() -> Path:
    """Resolve the active SQLite database path."""
    override = os.getenv("SAMPLE_APP_DB_PATH")
    if override:
        return Path(override)
    return DEFAULT_DB_PATH


def get_connection() -> sqlite3.Connection:
    """Open a SQLite connection with dict-like row access."""
    conn = sqlite3.connect(get_db_path())
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def _round_money(value: float) -> float:
    """Round currency values consistently to two decimal places."""
    return round(float(value), 2)


def init_db(reset: bool = True) -> None:
    """Apply schema.sql and seed baseline products, cart items, and orders."""
    db_path = get_db_path()
    if reset and db_path.exists():
        db_path.unlink()

    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    with get_connection() as conn:
        conn.executescript(schema_sql)
        _seed_data(conn)
        conn.commit()


def _seed_data(conn: sqlite3.Connection) -> None:
    """Populate initial demo records."""
    products = [
        (
            "Mechanical Split Keyboard",
            "Low-profile ergonomic split keyboard with hot-swap tactile switches.",
            189.00,
            "Hardware",
            14,
        ),
        (
            "USB-C 4K Capture Dock",
            "Aluminum dock with dual 4K60 HDMI outputs and 100W power delivery.",
            129.50,
            "Accessories",
            22,
        ),
        (
            "Noise-Isolating Studio Headphones",
            "Closed-back reference headphones tuned for long coding sessions.",
            249.00,
            "Audio",
            8,
        ),
        (
            "Desk Mat (Graphite)",
            "Water-resistant stitched wool-felt mat sized for full desk setups.",
            39.00,
            "Workspace",
            35,
        ),
    ]
    conn.executemany(
        """
        INSERT INTO products (name, description, price, category, stock)
        VALUES (?, ?, ?, ?, ?)
        """,
        products,
    )

    # Seed two items into the active cart so /checkout renders immediately.
    conn.executemany(
        "INSERT INTO cart_items (product_id, quantity) VALUES (?, ?)",
        [(1, 1), (4, 2)],
    )

    # Seed one historical order positionally so schema column renames surface at query time (/api/orders).
    conn.execute(
        """
        INSERT INTO orders
        VALUES (NULL, ?, ?, ?, ?, CURRENT_TIMESTAMP)
        """,
        ("Grace Hopper", "42 Compiler Lane, Arlington, VA", 168.50, "shipped"),
    )


def list_products() -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT id, name, description, price, category, stock FROM products ORDER BY id ASC"
        ).fetchall()
    return [dict(row) for row in rows]


def get_product(product_id: int) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT id, name, description, price, category, stock FROM products WHERE id = ?",
            (product_id,),
        ).fetchone()
    return dict(row) if row else None


def add_to_cart(product_id: int, quantity: int = 1) -> dict[str, Any]:
    with get_connection() as conn:
        existing = conn.execute(
            "SELECT id, quantity FROM cart_items WHERE product_id = ?",
            (product_id,),
        ).fetchone()
        if existing:
            new_qty = existing["quantity"] + quantity
            conn.execute(
                "UPDATE cart_items SET quantity = ? WHERE id = ?",
                (new_qty, existing["id"]),
            )
        else:
            conn.execute(
                "INSERT INTO cart_items (product_id, quantity) VALUES (?, ?)",
                (product_id, quantity),
            )
        conn.commit()
    return get_checkout_summary()


def get_checkout_summary() -> dict[str, Any]:
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT
                c.id AS cart_item_id,
                p.id AS product_id,
                p.name,
                p.price,
                c.quantity
            FROM cart_items c
            JOIN products p ON p.id = c.product_id
            ORDER BY c.id ASC
            """
        ).fetchall()

    items: list[dict[str, Any]] = []
    subtotal = 0.0
    for row in rows:
        line_total = _round_money(row["price"] * row["quantity"])
        subtotal += line_total
        items.append(
            {
                "cart_item_id": row["cart_item_id"],
                "product_id": row["product_id"],
                "name": row["name"],
                "price": row["price"],
                "quantity": row["quantity"],
                "line_total": line_total,
            }
        )

    subtotal = _round_money(subtotal)
    tax = _round_money(subtotal * 0.08)
    total_price = _round_money(subtotal + tax)
    return {
        "items": items,
        "item_count": sum(item["quantity"] for item in items),
        "subtotal": subtotal,
        "tax": tax,
        "total_price": total_price,
    }


def create_order(customer_name: str, shipping_address: str) -> dict[str, Any]:
    checkout = get_checkout_summary()
    total_amount = checkout["total_price"]
    with get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO orders (customer_name, shipping_address, total_amount, status)
            VALUES (?, ?, ?, 'confirmed')
            """,
            (customer_name, shipping_address, total_amount),
        )
        order_id = cursor.lastrowid
        conn.commit()
    return {
        "order_id": order_id,
        "customer_name": customer_name,
        "shipping_address": shipping_address,
        "total_amount": total_amount,
        "status": "confirmed",
    }


def list_orders() -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT id, customer_name, shipping_address, total_amount, status, created_at
            FROM orders
            ORDER BY id DESC
            """
        ).fetchall()
    return [dict(row) for row in rows]
