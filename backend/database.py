import os
import sqlite3
from datetime import datetime, date
from pathlib import Path
from contextlib import contextmanager

try:
    import psycopg2
    from psycopg2.extras import RealDictCursor
except ImportError:
    psycopg2 = None
    RealDictCursor = None


def get_database_url() -> str:
    url = (
        os.getenv("DATABASE_URL")
        or os.getenv("POSTGRES_URL")
        or os.getenv("NEON_DATABASE_URL")
        or ""
    ).strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    return url


def is_postgres_enabled() -> bool:
    return bool(get_database_url())


def _get_sqlite_path() -> Path:
    default_path = Path(__file__).resolve().parent.parent / "ejitas.db"
    if os.getenv("VERCEL"):
        # Vercel project directory is read-only; /tmp is writable as fallback if DATABASE_URL isn't configured yet
        return Path("/tmp/ejitas.db")
    return default_path


DB_PATH = _get_sqlite_path()


def _normalize_row(row):
    if row is None:
        return None
    if isinstance(row, sqlite3.Row):
        return row
    out = {}
    for k, v in dict(row).items():
        if isinstance(v, datetime):
            out[k] = v.strftime("%Y-%m-%d %H:%M:%S")
        elif isinstance(v, date):
            out[k] = v.isoformat()
        else:
            out[k] = v
    return out


class CompatCursor:
    """Normalizes SQL placeholders and row output across SQLite and PostgreSQL."""

    def __init__(self, raw_cursor, is_postgres: bool):
        self._cursor = raw_cursor
        self.is_postgres = is_postgres

    @property
    def lastrowid(self):
        return getattr(self._cursor, "lastrowid", None)

    def execute(self, sql: str, params=()):
        if self.is_postgres:
            sql = sql.replace("?", "%s")
        self._cursor.execute(sql, params or ())
        return self

    def fetchone(self):
        return _normalize_row(self._cursor.fetchone())

    def fetchall(self):
        return [_normalize_row(r) for r in self._cursor.fetchall()]


class CompatConnection:
    """Unified connection wrapper supporting context-managed transactions."""

    def __init__(self, raw_conn, is_postgres: bool):
        self._conn = raw_conn
        self.is_postgres = is_postgres

    def cursor(self):
        if self.is_postgres:
            return CompatCursor(self._conn.cursor(cursor_factory=RealDictCursor), True)
        return CompatCursor(self._conn.cursor(), False)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()


def get_db_connection() -> CompatConnection:
    db_url = get_database_url()
    if db_url:
        if psycopg2 is None:
            raise RuntimeError("psycopg2-binary is required when DATABASE_URL is set.")
        raw_conn = psycopg2.connect(db_url)
        return CompatConnection(raw_conn, is_postgres=True)

    raw_conn = sqlite3.connect(_get_sqlite_path())
    raw_conn.row_factory = sqlite3.Row
    return CompatConnection(raw_conn, is_postgres=False)


@contextmanager
def get_db():
    conn = get_db_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def insert_returning_id(cursor: CompatCursor, sql: str, params=()):
    """Executes an INSERT and returns the generated primary key ID on both SQLite and PostgreSQL."""
    if cursor.is_postgres:
        cursor.execute(sql.rstrip().rstrip(";") + " RETURNING id", params)
        row = cursor.fetchone()
        return row["id"] if row else None
    cursor.execute(sql, params)
    return cursor.lastrowid


def init_db():
    with get_db() as conn:
        cursor = conn.cursor()
        auto_id = "SERIAL PRIMARY KEY" if conn.is_postgres else "INTEGER PRIMARY KEY AUTOINCREMENT"
        num_type = "DOUBLE PRECISION" if conn.is_postgres else "REAL"

        # Products table
        cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS products (
            id {auto_id},
            slug TEXT UNIQUE NOT NULL,
            name TEXT NOT NULL,
            category TEXT NOT NULL,
            category_slug TEXT NOT NULL,
            price {num_type} NOT NULL,
            original_price {num_type} NOT NULL,
            discount_percent INTEGER DEFAULT 0,
            badge TEXT,
            rating {num_type} DEFAULT 4.8,
            reviews_count INTEGER DEFAULT 1,
            edition_tag TEXT DEFAULT 'Atelier Signature • Edition No. 04',
            short_description TEXT,
            description TEXT,
            material TEXT,
            lining TEXT,
            hardware TEXT,
            dimensions TEXT,
            provenance TEXT DEFAULT 'Handcrafted in Jaipur, India',
            stock_quantity INTEGER DEFAULT 50,
            colors TEXT,
            images TEXT,
            specifications TEXT,
            is_featured INTEGER DEFAULT 0,
            is_bestseller INTEGER DEFAULT 0,
            is_new INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """)

        # Reviews table
        cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS reviews (
            id {auto_id},
            product_id INTEGER NOT NULL,
            author TEXT NOT NULL,
            location TEXT,
            rating INTEGER NOT NULL,
            title TEXT,
            comment TEXT NOT NULL,
            verified INTEGER DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE
        );
        """)

        # Cart items table
        cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS cart_items (
            id {auto_id},
            session_id TEXT NOT NULL,
            product_id INTEGER NOT NULL,
            color TEXT,
            quantity INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE,
            UNIQUE(session_id, product_id, color)
        );
        """)

        # Wishlist table
        cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS wishlist_items (
            id {auto_id},
            session_id TEXT NOT NULL,
            product_id INTEGER NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE,
            UNIQUE(session_id, product_id)
        );
        """)

        # Coupons table
        cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS coupons (
            code TEXT PRIMARY KEY,
            discount_percent {num_type} DEFAULT 0,
            discount_amount {num_type} DEFAULT 0,
            min_order {num_type} DEFAULT 0,
            description TEXT,
            is_active INTEGER DEFAULT 1
        );
        """)

        # Orders table
        cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS orders (
            id {auto_id},
            order_number TEXT UNIQUE NOT NULL,
            session_id TEXT NOT NULL,
            customer_name TEXT NOT NULL,
            customer_email TEXT NOT NULL,
            customer_phone TEXT NOT NULL,
            address_line1 TEXT NOT NULL,
            address_line2 TEXT,
            landmark TEXT,
            city TEXT NOT NULL,
            state TEXT NOT NULL,
            postal_code TEXT NOT NULL,
            delivery_option TEXT DEFAULT 'express',
            payment_method TEXT NOT NULL,
            payment_status TEXT DEFAULT 'Paid',
            subtotal {num_type} NOT NULL,
            coupon_code TEXT,
            discount {num_type} DEFAULT 0.0,
            shipping_fee {num_type} DEFAULT 0.0,
            total {num_type} NOT NULL,
            order_status TEXT DEFAULT 'Confirmed',
            tracking_number TEXT,
            estimated_delivery TEXT,
            payment_reference TEXT,
            notes TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """)

        # Safe migration for existing databases missing payment_reference
        if conn.is_postgres:
            cursor.execute("ALTER TABLE orders ADD COLUMN IF NOT EXISTS payment_reference TEXT;")
        else:
            cursor.execute("PRAGMA table_info(orders)")
            cols = {r["name"] for r in cursor.fetchall()}
            if "payment_reference" not in cols:
                cursor.execute("ALTER TABLE orders ADD COLUMN payment_reference TEXT;")

        # Order Items table
        cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS order_items (
            id {auto_id},
            order_id INTEGER NOT NULL,
            product_id INTEGER NOT NULL,
            product_name TEXT NOT NULL,
            product_image TEXT NOT NULL,
            color TEXT,
            price {num_type} NOT NULL,
            quantity INTEGER NOT NULL,
            total {num_type} NOT NULL,
            FOREIGN KEY (order_id) REFERENCES orders(id) ON DELETE CASCADE
        );
        """)

        # Concierge inquiries table
        cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS concierge_inquiries (
            id {auto_id},
            name TEXT NOT NULL,
            phone TEXT NOT NULL,
            email TEXT,
            occasion TEXT,
            notes TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """)

        # Customers table
        cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS customers (
            id {auto_id},
            name TEXT NOT NULL,
            email TEXT UNIQUE NOT NULL,
            phone TEXT,
            address_line1 TEXT,
            address_line2 TEXT,
            landmark TEXT,
            city TEXT,
            state TEXT,
            postal_code TEXT,
            total_orders INTEGER DEFAULT 0,
            total_spent {num_type} DEFAULT 0.0,
            last_order_date TIMESTAMP,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """)

        # Newsletter / Privilege Club Subscribers table
        cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS newsletter_subscribers (
            id {auto_id},
            email TEXT UNIQUE NOT NULL,
            source TEXT DEFAULT 'vip_club_form',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """)

        # Email Notifications Log table
        cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS email_notifications (
            id {auto_id},
            recipient TEXT NOT NULL,
            subject TEXT NOT NULL,
            event_type TEXT NOT NULL,
            reference_id TEXT,
            payload_json TEXT,
            status TEXT DEFAULT 'sent',
            sent_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """)


if __name__ == "__main__":
    init_db()
    target = "PostgreSQL (DATABASE_URL)" if is_postgres_enabled() else str(_get_sqlite_path())
    print("Database initialized successfully at", target)
