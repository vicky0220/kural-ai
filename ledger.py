"""
Kural AI — Pure-Python Deterministic Accounting, Multi-Store Isolation & GSTR-1 Engine
Zero LLM arithmetic. Dual-backend: Cloud SQL PostgreSQL (production) + SQLite WAL (local fallback).
"""

import csv
import io
import os
import sqlite3
from datetime import datetime, timezone as _kural_tz, timedelta as _kural_td
from typing import Any, Dict, List, Optional, Tuple

import kirana_kb as kb

try:
    import psycopg2
    import psycopg2.extras
    HAS_PSYCOPG2 = True
except ImportError:
    HAS_PSYCOPG2 = False

_IST = _kural_tz(_kural_td(hours=5, minutes=30))
DB_PATH = os.getenv("KURAL_DB_PATH", os.path.join("data", "kural.db"))
DEFAULT_STORE_ID = "store_1_chennai"

PILOT_STORES = [
    ("store_1_chennai", "Lakshmi Stores (Chennai)", "Chennai, TN", "ta-IN"),
    ("store_2_uttarkashi", "Himalaya Kirana (Uttarkashi)", "Uttarkashi, UK", "hi-IN"),
    ("store_3_chennai_main", "Murugan Mart (Chennai Main Rd)", "Chennai, TN", "ta-IN"),
    ("store_4_uttarkashi", "Ganga General Store (Uttarkashi)", "Uttarkashi, UK", "hi-IN"),
]


def _use_postgres() -> bool:
    return HAS_PSYCOPG2 and bool(
        os.getenv("DATABASE_URL") or os.getenv("CLOUD_SQL_CONNECTION_NAME")
    )


def get_db_status() -> Dict[str, str]:
    if _use_postgres():
        conn_name = os.getenv("CLOUD_SQL_CONNECTION_NAME", "")
        mode = "cloud_sql_unix_socket" if conn_name else "postgres_tcp"
        return {"backend": "postgresql", "mode": mode, "instance": conn_name or "DATABASE_URL"}
    return {"backend": "sqlite", "mode": "local_wal", "instance": DB_PATH}


class _DBWrapper:
    """Thin dialect wrapper so all accounting logic runs identically on PostgreSQL and SQLite."""

    def __init__(self, conn: Any, is_pg: bool):
        self.conn = conn
        self.is_pg = is_pg

    def _sql(self, query: str) -> str:
        return query.replace("?", "%s") if self.is_pg else query

    def execute(self, query: str, params: Tuple = ()) -> Any:
        sql = self._sql(query)
        if self.is_pg:
            cur = self.conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
            cur.execute(sql, params)
            return cur
        return self.conn.execute(sql, params)

    def insert_returning_id(self, query: str, params: Tuple = ()) -> int:
        if self.is_pg:
            cur = self.conn.cursor()
            cur.execute(self._sql(query) + " RETURNING id", params)
            row_id = cur.fetchone()[0]
            cur.close()
            return int(row_id)
        cur = self.conn.execute(query, params)
        return int(cur.lastrowid)

    def fetchone(self, query: str, params: Tuple = ()) -> Optional[Dict]:
        cur = self.execute(query, params)
        row = cur.fetchone()
        if self.is_pg:
            cur.close()
        return dict(row) if row else None

    def fetchall(self, query: str, params: Tuple = ()) -> List[Dict]:
        cur = self.execute(query, params)
        rows = [dict(r) for r in cur.fetchall()]
        if self.is_pg:
            cur.close()
        return rows

    def commit(self) -> None:
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()


def _get_conn() -> _DBWrapper:
    if _use_postgres():
        conn_name = os.getenv("CLOUD_SQL_CONNECTION_NAME", "").strip()
        if conn_name:
            conn = psycopg2.connect(
                dbname=os.getenv("DB_NAME", "kural_ledger"),
                user=os.getenv("DB_USER", "kural_user"),
                password=os.getenv("DB_PASS", ""),
                host=f"/cloudsql/{conn_name}",
            )
        else:
            conn = psycopg2.connect(os.getenv("DATABASE_URL"))
        return _DBWrapper(conn, is_pg=True)

    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return _DBWrapper(conn, is_pg=False)


def _compute_gst_split(total_amount: float, gst_rate: float) -> Tuple[float, float, float]:
    """Compute inclusive MRP tax breakdown: (taxable_value, cgst, sgst)."""
    total_amount = round(float(total_amount), 2)
    if gst_rate <= 0 or total_amount <= 0:
        return total_amount, 0.0, 0.0
    taxable = round(total_amount / (1.0 + gst_rate / 100.0), 2)
    total_tax = round(total_amount - taxable, 2)
    cgst = round(total_tax / 2.0, 2)
    sgst = round(total_tax - cgst, 2)
    return taxable, cgst, sgst


def _seed_store_defaults(db: _DBWrapper, store_id: str, lang: str = "ta-IN") -> None:
    cnt = db.fetchone("SELECT COUNT(*) AS c FROM inventory WHERE store_id = ?", (store_id,))["c"]
    if cnt == 0:
        for s in kb.SKUS:
            db.execute(
                """
                INSERT INTO inventory (
                    store_id, sku_id, name, tamil_name, hindi_name,
                    hsn, uqc, gst_rate, default_price, stock_qty, reorder_level
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    store_id, s["sku_id"], s["name"], s["tamil_name"], s["hindi_name"],
                    s["hsn"], s["uqc"], s["gst_rate"], s["default_price"],
                    s["stock_qty"], s["reorder_level"],
                ),
            )

    now_iso = datetime.now(_IST).isoformat(timespec="seconds")
    ccnt = db.fetchone("SELECT COUNT(*) AS c FROM customers WHERE store_id = ?", (store_id,))["c"]
    if ccnt == 0:
        demo_karthiks = [
            ("Karthik (2nd Street)", "", 0.0, lang, "Demo duplicate-name check"),
            ("Auto Karthik", "", 0.0, lang, "Demo duplicate-name check"),
        ]
        for name, phone, balance, lang_code, notes in demo_karthiks:
            db.execute(
                """
                INSERT INTO customers (store_id, name, phone, balance, language, notes, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (store_id, name, phone, balance, lang_code, notes, now_iso),
            )


def init_db(force_reseed: bool = False) -> None:
    """Create multi-store schema on PostgreSQL or SQLite and seed the 4 pilot kirana stores."""
    db = _get_conn()
    id_col = "SERIAL PRIMARY KEY" if db.is_pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
    num_type = "DOUBLE PRECISION" if db.is_pg else "REAL"

    # Migrate legacy single-store SQLite DB cleanly if upgrading from v1
    if not db.is_pg:
        tables = [r["name"] for r in db.fetchall("SELECT name FROM sqlite_master WHERE type='table'")]
        if "inventory" in tables:
            cols = [r["name"] for r in db.fetchall("PRAGMA table_info(inventory)")]
            if "store_id" not in cols:
                for t in ("transactions", "lost_sales", "session_logs", "customers", "inventory"):
                    db.execute(f"DROP TABLE IF EXISTS {t}")

    ddl_statements = [
        """
        CREATE TABLE IF NOT EXISTS stores (
            store_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            city TEXT NOT NULL,
            default_language TEXT NOT NULL DEFAULT 'ta-IN',
            created_at TEXT NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS inventory (
            store_id TEXT NOT NULL DEFAULT '{DEFAULT_STORE_ID}',
            sku_id TEXT NOT NULL,
            name TEXT NOT NULL,
            tamil_name TEXT,
            hindi_name TEXT,
            hsn TEXT NOT NULL,
            uqc TEXT NOT NULL,
            gst_rate {num_type} NOT NULL,
            default_price {num_type} NOT NULL,
            stock_qty {num_type} NOT NULL,
            reorder_level {num_type} NOT NULL,
            PRIMARY KEY (store_id, sku_id)
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS customers (
            id {id_col},
            store_id TEXT NOT NULL DEFAULT '{DEFAULT_STORE_ID}',
            name TEXT NOT NULL,
            phone TEXT DEFAULT '',
            balance {num_type} NOT NULL DEFAULT 0.0,
            language TEXT NOT NULL DEFAULT 'ta-IN',
            notes TEXT DEFAULT '',
            updated_at TEXT NOT NULL,
            UNIQUE (store_id, name)
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS transactions (
            id {id_col},
            store_id TEXT NOT NULL DEFAULT '{DEFAULT_STORE_ID}',
            ts TEXT NOT NULL,
            hour_of_day INTEGER NOT NULL,
            intent TEXT NOT NULL,
            customer_name TEXT DEFAULT '',
            sku_id TEXT DEFAULT 'MISC_ITEM',
            item_name TEXT NOT NULL,
            qty {num_type} NOT NULL DEFAULT 1.0,
            amount {num_type} NOT NULL DEFAULT 0.0,
            paid_amount {num_type} NOT NULL DEFAULT 0.0,
            credit_amount {num_type} NOT NULL DEFAULT 0.0,
            payment_mode TEXT NOT NULL DEFAULT 'CASH',
            hsn TEXT NOT NULL DEFAULT '2106',
            uqc TEXT NOT NULL DEFAULT 'PCS',
            gst_rate {num_type} NOT NULL DEFAULT 0.0,
            taxable_value {num_type} NOT NULL DEFAULT 0.0,
            cgst {num_type} NOT NULL DEFAULT 0.0,
            sgst {num_type} NOT NULL DEFAULT 0.0,
            raw_transcript TEXT DEFAULT '',
            weather TEXT DEFAULT 'Normal',
            occasion TEXT DEFAULT 'Regular',
            is_voided INTEGER NOT NULL DEFAULT 0
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS lost_sales (
            id {id_col},
            store_id TEXT NOT NULL DEFAULT '{DEFAULT_STORE_ID}',
            ts TEXT NOT NULL,
            hour_of_day INTEGER NOT NULL,
            sku_id TEXT DEFAULT 'MISC_ITEM',
            item_name TEXT NOT NULL,
            qty {num_type} NOT NULL DEFAULT 1.0,
            est_lost_revenue {num_type} NOT NULL DEFAULT 0.0,
            reason TEXT NOT NULL DEFAULT 'STOCKOUT',
            raw_transcript TEXT DEFAULT ''
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS session_logs (
            id {id_col},
            store_id TEXT NOT NULL DEFAULT '{DEFAULT_STORE_ID}',
            ts TEXT NOT NULL,
            source TEXT NOT NULL,
            language TEXT DEFAULT 'ta-IN',
            transcript TEXT DEFAULT '',
            english_transcript TEXT DEFAULT '',
            intent TEXT DEFAULT '',
            action_taken TEXT DEFAULT '',
            provider TEXT DEFAULT 'offline'
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS pilot_telemetry (
            store_id TEXT NOT NULL,
            day_date TEXT NOT NULL,
            txns_logged INTEGER NOT NULL DEFAULT 0,
            udhaar_recovered_inr {num_type} NOT NULL DEFAULT 0.0,
            echoes_rejected INTEGER NOT NULL DEFAULT 0,
            human_overrides INTEGER NOT NULL DEFAULT 0,
            digest_played INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (store_id, day_date)
        )
        """,
    ]

    for stmt in ddl_statements:
        db.execute(stmt)

    if force_reseed:
        for t in ("transactions", "lost_sales", "session_logs", "customers", "inventory", "pilot_telemetry"):
            db.execute(f"DELETE FROM {t}")

    now_iso = datetime.now(_IST).isoformat(timespec="seconds")
    for sid, sname, city, lang in PILOT_STORES:
        existing = db.fetchone("SELECT store_id FROM stores WHERE store_id = ?", (sid,))
        if not existing:
            db.execute(
                "INSERT INTO stores (store_id, name, city, default_language, created_at) VALUES (?, ?, ?, ?, ?)",
                (sid, sname, city, lang, now_iso),
            )
        _seed_store_defaults(db, sid, lang)

    db.commit()
    db.close()


def list_stores() -> List[Dict]:
    db = _get_conn()
    rows = db.fetchall("SELECT * FROM stores ORDER BY store_id ASC")
    db.close()
    return rows


def record_pilot_event(
    store_id: str = DEFAULT_STORE_ID,
    txns_delta: int = 0,
    udhaar_recovered_delta: float = 0.0,
    echoes_rejected_delta: int = 0,
    human_overrides_delta: int = 0,
    digest_played_delta: int = 0,
    day_date: Optional[str] = None,
) -> None:
    """Upsert daily pilot retention telemetry per store in Cloud SQL / SQLite."""
    today = day_date or datetime.now(_IST).strftime("%Y-%m-%d")
    db = _get_conn()
    row = db.fetchone(
        "SELECT * FROM pilot_telemetry WHERE store_id = ? AND day_date = ?",
        (store_id, today),
    )
    if not row:
        db.execute(
            """
            INSERT INTO pilot_telemetry (
                store_id, day_date, txns_logged, udhaar_recovered_inr,
                echoes_rejected, human_overrides, digest_played
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                store_id, today, txns_delta, round(udhaar_recovered_delta, 2),
                echoes_rejected_delta, human_overrides_delta, digest_played_delta,
            ),
        )
    else:
        db.execute(
            """
            UPDATE pilot_telemetry
            SET txns_logged = txns_logged + ?,
                udhaar_recovered_inr = udhaar_recovered_inr + ?,
                echoes_rejected = echoes_rejected + ?,
                human_overrides = human_overrides + ?,
                digest_played = digest_played + ?
            WHERE store_id = ? AND day_date = ?
            """,
            (
                txns_delta, round(udhaar_recovered_delta, 2),
                echoes_rejected_delta, human_overrides_delta, digest_played_delta,
                store_id, today,
            ),
        )
    db.commit()
    db.close()


def get_pilot_retention_report() -> Dict:
    """Return multi-store pilot retention & observability metrics across all stores."""
    db = _get_conn()
    stores = db.fetchall("SELECT * FROM stores ORDER BY store_id ASC")
    telemetry = db.fetchall("SELECT * FROM pilot_telemetry ORDER BY day_date DESC")
    db.close()

    by_store: Dict[str, List[Dict]] = {s["store_id"]: [] for s in stores}
    for row in telemetry:
        by_store.setdefault(row["store_id"], []).append(row)

    store_cards = []
    total_txns = 0
    total_recovered = 0.0
    total_echoes = 0
    total_overrides = 0
    active_stores = 0

    for s in stores:
        sid = s["store_id"]
        days = by_store.get(sid, [])
        st_txns = sum(int(d["txns_logged"]) for d in days)
        st_rec = round(sum(float(d["udhaar_recovered_inr"]) for d in days), 2)
        st_echoes = sum(int(d["echoes_rejected"]) for d in days)
        st_over = sum(int(d["human_overrides"]) for d in days)
        st_digests = sum(int(d["digest_played"]) for d in days)
        active_days = len([d for d in days if int(d["txns_logged"]) > 0])
        if active_days > 0:
            active_stores += 1
        total_txns += st_txns
        total_recovered += st_rec
        total_echoes += st_echoes
        total_overrides += st_over
        store_cards.append({
            "store_id": sid,
            "name": s["name"],
            "city": s["city"],
            "language": s["default_language"],
            "active_days": active_days,
            "txns_logged": st_txns,
            "udhaar_recovered_inr": st_rec,
            "echoes_rejected": st_echoes,
            "human_overrides": st_over,
            "digests_played": st_digests,
            "override_rate_pct": round((st_over / st_txns) * 100.0, 2) if st_txns else 0.0,
        })

    return {
        "db_status": get_db_status(),
        "total_stores": len(stores),
        "active_stores": active_stores,
        "total_txns_logged": total_txns,
        "total_udhaar_recovered_inr": round(total_recovered, 2),
        "total_echoes_rejected": total_echoes,
        "overall_override_rate_pct": round((total_overrides / total_txns) * 100.0, 2) if total_txns else 0.0,
        "stores": store_cards,
    }


def clear_shop_data(store_id: str = DEFAULT_STORE_ID) -> None:
    """Wipe a single store's ledger to ₹0 while keeping other stores untouched."""
    db = _get_conn()
    for t in ("transactions", "lost_sales", "session_logs", "customers", "inventory"):
        db.execute(f"DELETE FROM {t} WHERE store_id = ?", (store_id,))
    for s in kb.SKUS:
        db.execute(
            """
            INSERT INTO inventory (
                store_id, sku_id, name, tamil_name, hindi_name,
                hsn, uqc, gst_rate, default_price, stock_qty, reorder_level
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                store_id, s["sku_id"], s["name"], s["tamil_name"], s["hindi_name"],
                s["hsn"], s["uqc"], s["gst_rate"], s["default_price"],
                s["stock_qty"], s["reorder_level"],
            ),
        )
    db.commit()
    db.close()


def log_session_event(
    source: str,
    transcript: str,
    intent: str,
    action_taken: str,
    language: str = "ta-IN",
    provider: str = "offline",
    english_transcript: str = "",
    store_id: str = DEFAULT_STORE_ID,
) -> None:
    db = _get_conn()
    db.execute(
        """
        INSERT INTO session_logs (store_id, ts, source, language, transcript, english_transcript, intent, action_taken, provider)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            store_id, datetime.now(_IST).isoformat(timespec="seconds"),
            source, language, transcript, english_transcript, intent, action_taken, provider,
        ),
    )
    db.commit()
    db.close()


def resolve_customer(name_query: str, store_id: str = DEFAULT_STORE_ID) -> Dict:
    cleaned = (name_query or "").strip()
    if not cleaned:
        return {"status": "none", "customer": None}

    db = _get_conn()
    rows = db.fetchall("SELECT * FROM customers WHERE store_id = ?", (store_id,))
    db.close()

    q_lower = cleaned.lower()
    for r in rows:
        if r["name"].lower() == q_lower:
            return {"status": "exact", "customer": r}

    matches = [r for r in rows if q_lower in r["name"].lower() or r["name"].lower() in q_lower]
    if len(matches) == 1:
        return {"status": "exact", "customer": matches[0]}
    if len(matches) > 1:
        return {"status": "ambiguous", "matches": matches}

    return {"status": "new", "name": cleaned.title()}


def _ensure_customer(db: _DBWrapper, name: str, language: str = "ta-IN", store_id: str = DEFAULT_STORE_ID) -> Dict:
    row = db.fetchone(
        "SELECT * FROM customers WHERE store_id = ? AND LOWER(name) = LOWER(?)",
        (store_id, name),
    )
    if row:
        return row
    now_iso = datetime.now(_IST).isoformat(timespec="seconds")
    db.execute(
        "INSERT INTO customers (store_id, name, phone, balance, language, notes, updated_at) VALUES (?, ?, '', 0.0, ?, 'Added by voice', ?)",
        (store_id, name.title(), language, now_iso),
    )
    return db.fetchone(
        "SELECT * FROM customers WHERE store_id = ? AND LOWER(name) = LOWER(?)",
        (store_id, name),
    )


def record_transaction(
    intent: str,
    item_name: str,
    amount: float,
    sku_id: str = "MISC_ITEM",
    qty: float = 1.0,
    customer_name: str = "",
    payment_mode: str = "CASH",
    paid_amount: Optional[float] = None,
    credit_amount: Optional[float] = None,
    raw_transcript: str = "",
    language: str = "ta-IN",
    weather: str = "Normal",
    occasion: str = "Regular",
    store_id: str = DEFAULT_STORE_ID,
) -> Dict:
    """Deterministically record a transaction with strict store_id tenant isolation."""
    db = _get_conn()
    now = datetime.now(_IST)
    now_iso = now.isoformat(timespec="seconds")

    sku = db.fetchone("SELECT * FROM inventory WHERE store_id = ? AND sku_id = ?", (store_id, sku_id))
    if not sku:
        sku = kb.get_sku_by_id("MISC_ITEM")

    amount = round(float(amount), 2)
    qty = round(float(qty), 3) if qty and qty > 0 else 1.0

    is_split = (
        payment_mode == "SPLIT"
        and paid_amount is not None
        and credit_amount is not None
        and float(paid_amount) > 0
        and float(credit_amount) > 0
    )
    if is_split:
        paid_amount = round(float(paid_amount), 2)
        credit_amount = round(float(credit_amount), 2)
        amount = round(paid_amount + credit_amount, 2)
    elif intent == "CREDIT_UDHAAR":
        paid_amount, credit_amount, payment_mode = 0.0, amount, "CREDIT"
    elif intent == "OFFSET_ADJUSTMENT":
        paid_amount, credit_amount, payment_mode = 0.0, amount, "OFFSET"
    elif intent == "UDHAAR_REPAID":
        paid_amount, credit_amount = amount, -amount
    elif intent == "RETURN_REFUND":
        if customer_name and payment_mode == "CREDIT":
            paid_amount, credit_amount = 0.0, -amount
        else:
            paid_amount, credit_amount = -amount, 0.0
    else:
        paid_amount, credit_amount = amount, 0.0

    if intent == "UDHAAR_REPAID":
        taxable, cgst, sgst, gst_rate = 0.0, 0.0, 0.0, 0.0
    else:
        sign = -1.0 if intent == "RETURN_REFUND" else 1.0
        taxable, cgst, sgst = _compute_gst_split(amount, sku["gst_rate"])
        taxable, cgst, sgst = round(sign * taxable, 2), round(sign * cgst, 2), round(sign * sgst, 2)
        gst_rate = sku["gst_rate"]

    customer_before = None
    customer_after = None
    final_customer_name = ""
    if customer_name:
        cust = _ensure_customer(db, customer_name, language, store_id=store_id)
        final_customer_name = cust["name"]
        customer_before = round(float(cust["balance"]), 2)
        customer_after = round(customer_before + credit_amount, 2)
        db.execute(
            "UPDATE customers SET balance = ?, updated_at = ? WHERE id = ? AND store_id = ?",
            (customer_after, now_iso, cust["id"], store_id),
        )

    low_stock_alert = False
    new_stock = None
    if intent in ("SALE", "CREDIT_UDHAAR", "OFFSET_ADJUSTMENT", "BRAND_SUBSTITUTION") and sku["sku_id"] != "MISC_ITEM":
        new_stock = max(0.0, round(float(sku["stock_qty"]) - qty, 3))
        db.execute("UPDATE inventory SET stock_qty = ? WHERE store_id = ? AND sku_id = ?", (new_stock, store_id, sku["sku_id"]))
        low_stock_alert = new_stock <= float(sku["reorder_level"])
    elif intent == "RETURN_REFUND" and sku["sku_id"] != "MISC_ITEM":
        new_stock = round(float(sku["stock_qty"]) + qty, 3)
        db.execute("UPDATE inventory SET stock_qty = ? WHERE store_id = ? AND sku_id = ?", (new_stock, store_id, sku["sku_id"]))

    txn_id = db.insert_returning_id(
        """
        INSERT INTO transactions (
            store_id, ts, hour_of_day, intent, customer_name, sku_id, item_name, qty,
            amount, paid_amount, credit_amount, payment_mode,
            hsn, uqc, gst_rate, taxable_value, cgst, sgst,
            raw_transcript, weather, occasion, is_voided
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
        """,
        (
            store_id, now_iso, now.hour, intent, final_customer_name, sku["sku_id"], item_name or sku["name"], qty,
            amount, paid_amount, credit_amount, payment_mode,
            sku["hsn"], sku["uqc"], gst_rate, taxable, cgst, sgst,
            raw_transcript, weather, occasion,
        ),
    )
    db.commit()
    db.close()

    record_pilot_event(
        store_id=store_id,
        txns_delta=1,
        udhaar_recovered_delta=paid_amount if intent == "UDHAAR_REPAID" else 0.0,
    )

    return {
        "txn_id": txn_id,
        "store_id": store_id,
        "intent": intent,
        "item_name": item_name or sku["name"],
        "sku_id": sku["sku_id"],
        "qty": qty,
        "amount": amount,
        "paid_amount": paid_amount,
        "credit_amount": credit_amount,
        "payment_mode": payment_mode,
        "customer_name": final_customer_name,
        "customer_balance_before": customer_before,
        "customer_balance_after": customer_after,
        "low_stock_alert": low_stock_alert,
        "remaining_stock": new_stock,
        "hsn": sku["hsn"],
        "gst_rate": gst_rate,
    }


def log_sale(
    item_name: str,
    amount: float,
    sku_id: str = "MISC_ITEM",
    qty: float = 1.0,
    payment_mode: str = "CASH",
    raw_transcript: str = "",
    store_id: str = DEFAULT_STORE_ID,
) -> Dict:
    """Convenience alias used by UPI echo confirmation and Gemini Live tool calls."""
    return record_transaction(
        intent="SALE", item_name=item_name, amount=amount, sku_id=sku_id,
        qty=qty, payment_mode=payment_mode, raw_transcript=raw_transcript, store_id=store_id,
    )


def record_lost_sale(
    item_name: str,
    sku_id: str = "MISC_ITEM",
    qty: float = 1.0,
    est_lost_revenue: Optional[float] = None,
    reason: str = "STOCKOUT",
    raw_transcript: str = "",
    store_id: str = DEFAULT_STORE_ID,
) -> Dict:
    sku = kb.get_sku_by_id(sku_id)
    qty = round(float(qty), 3) if qty and qty > 0 else 1.0
    est_lost_revenue = (
        round(float(sku["default_price"]) * qty, 2)
        if est_lost_revenue is None or est_lost_revenue <= 0
        else round(float(est_lost_revenue), 2)
    )
    now = datetime.now(_IST)
    db = _get_conn()
    lost_id = db.insert_returning_id(
        """
        INSERT INTO lost_sales (store_id, ts, hour_of_day, sku_id, item_name, qty, est_lost_revenue, reason, raw_transcript)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (store_id, now.isoformat(timespec="seconds"), now.hour, sku["sku_id"], item_name or sku["name"], qty, est_lost_revenue, reason, raw_transcript),
    )
    db.commit()
    db.close()
    return {
        "lost_id": lost_id, "store_id": store_id, "item_name": item_name or sku["name"],
        "sku_id": sku["sku_id"], "qty": qty, "est_lost_revenue": est_lost_revenue, "reason": reason,
    }


def amend_last_transaction(
    new_amount: Optional[float] = None,
    new_qty: Optional[float] = None,
    new_payment_mode: Optional[str] = None,
    new_paid_amount: Optional[float] = None,
    new_credit_amount: Optional[float] = None,
    new_customer_name: Optional[str] = None,
    store_id: str = DEFAULT_STORE_ID,
) -> Optional[Dict]:
    db = _get_conn()
    txn = db.fetchone(
        "SELECT * FROM transactions WHERE store_id = ? AND is_voided = 0 ORDER BY id DESC LIMIT 1",
        (store_id,),
    )
    if not txn:
        db.close()
        return None

    old_credit = float(txn["credit_amount"])
    old_amount = float(txn["amount"])
    updated_amount = round(float(new_amount), 2) if new_amount is not None else old_amount
    updated_qty = round(float(new_qty), 3) if new_qty is not None else float(txn["qty"])
    updated_mode = new_payment_mode or txn["payment_mode"]
    updated_cust = (new_customer_name or "").strip() or txn["customer_name"]

    if new_paid_amount is not None and new_credit_amount is not None:
        updated_paid = round(float(new_paid_amount), 2)
        updated_credit = round(float(new_credit_amount), 2)
        updated_amount = round(updated_paid + updated_credit, 2)
        updated_mode = "SPLIT"
    elif txn["intent"] in ("CREDIT_UDHAAR", "OFFSET_ADJUSTMENT"):
        updated_paid, updated_credit = 0.0, updated_amount
    elif txn["intent"] == "UDHAAR_REPAID":
        updated_paid, updated_credit = updated_amount, -updated_amount
    else:
        updated_paid, updated_credit = updated_amount, 0.0

    taxable, cgst, sgst = (
        (0.0, 0.0, 0.0)
        if txn["intent"] == "UDHAAR_REPAID"
        else _compute_gst_split(updated_amount, float(txn["gst_rate"]))
    )

    customer_after = None
    if updated_cust:
        delta = round(updated_credit - old_credit, 2)
        cust = _ensure_customer(db, updated_cust, store_id=store_id)
        customer_after = round(float(cust["balance"]) + delta, 2)
        db.execute(
            "UPDATE customers SET balance = ?, updated_at = ? WHERE id = ? AND store_id = ?",
            (customer_after, datetime.now(_IST).isoformat(timespec="seconds"), cust["id"], store_id),
        )
        updated_cust = cust["name"]

    db.execute(
        """
        UPDATE transactions
        SET amount = ?, qty = ?, paid_amount = ?, credit_amount = ?, payment_mode = ?,
            customer_name = ?, taxable_value = ?, cgst = ?, sgst = ?
        WHERE id = ? AND store_id = ?
        """,
        (updated_amount, updated_qty, updated_paid, updated_credit, updated_mode, updated_cust, taxable, cgst, sgst, txn["id"], store_id),
    )
    db.commit()
    db.close()

    record_pilot_event(store_id=store_id, human_overrides_delta=1)
    return {
        "txn_id": txn["id"], "store_id": store_id, "item_name": txn["item_name"],
        "old_amount": old_amount, "new_amount": updated_amount,
        "customer_name": updated_cust, "customer_balance_after": customer_after, "payment_mode": updated_mode,
    }


def void_transaction_by_id(txn_id: int, store_id: str = DEFAULT_STORE_ID) -> bool:
    db = _get_conn()
    cur = db.execute("UPDATE transactions SET is_voided = 1 WHERE id = ? AND store_id = ? AND is_voided = 0", (txn_id, store_id))
    changed = cur.rowcount > 0
    if db.is_pg:
        cur.close()
    db.commit()
    db.close()
    return changed


def update_transaction_payment_mode(txn_id: int, new_mode: str, store_id: str = DEFAULT_STORE_ID) -> Optional[Dict]:
    mode = (new_mode or "UPI").upper()
    db = _get_conn()
    txn = db.fetchone(
        "SELECT id, item_name, amount, payment_mode FROM transactions WHERE id = ? AND store_id = ? AND is_voided = 0",
        (txn_id, store_id),
    )
    if not txn:
        db.close()
        return None
    old_mode = txn["payment_mode"]
    db.execute("UPDATE transactions SET payment_mode = ? WHERE id = ? AND store_id = ?", (mode, txn["id"], store_id))
    db.commit()
    db.close()
    return {"txn_id": txn["id"], "item_name": txn["item_name"], "amount": txn["amount"], "old_mode": old_mode, "payment_mode": mode}


def reconcile_upi_echo(amount: Optional[float] = None, store_id: str = DEFAULT_STORE_ID) -> Optional[Dict]:
    db = _get_conn()
    if amount is not None and amount > 0:
        txn = db.fetchone(
            "SELECT * FROM transactions WHERE store_id = ? AND is_voided = 0 AND ABS(amount - ?) < 0.01 ORDER BY id DESC LIMIT 1",
            (store_id, float(amount)),
        )
    else:
        txn = db.fetchone(
            "SELECT * FROM transactions WHERE store_id = ? AND is_voided = 0 ORDER BY id DESC LIMIT 1",
            (store_id,),
        )
    if not txn:
        db.close()
        record_pilot_event(store_id=store_id, echoes_rejected_delta=1)
        return None

    db.execute("UPDATE transactions SET payment_mode = 'UPI' WHERE id = ? AND store_id = ?", (txn["id"], store_id))
    db.commit()
    db.close()
    record_pilot_event(store_id=store_id, echoes_rejected_delta=1)
    return {"txn_id": txn["id"], "amount": txn["amount"], "item_name": txn["item_name"], "status": "reconciled_upi"}


def undo_last_transaction(store_id: str = DEFAULT_STORE_ID) -> Optional[Dict]:
    db = _get_conn()
    txn = db.fetchone(
        "SELECT * FROM transactions WHERE store_id = ? AND is_voided = 0 ORDER BY id DESC LIMIT 1",
        (store_id,),
    )
    if not txn:
        db.close()
        return None

    db.execute("UPDATE transactions SET is_voided = 1 WHERE id = ? AND store_id = ?", (txn["id"], store_id))
    customer_after = None
    if txn["customer_name"] and float(txn["credit_amount"]) != 0.0:
        cust = db.fetchone("SELECT * FROM customers WHERE store_id = ? AND name = ?", (store_id, txn["customer_name"]))
        if cust:
            customer_after = round(float(cust["balance"]) - float(txn["credit_amount"]), 2)
            db.execute(
                "UPDATE customers SET balance = ?, updated_at = ? WHERE id = ? AND store_id = ?",
                (customer_after, datetime.now(_IST).isoformat(timespec="seconds"), cust["id"], store_id),
            )

    if txn["intent"] in ("SALE", "CREDIT_UDHAAR", "OFFSET_ADJUSTMENT", "BRAND_SUBSTITUTION") and txn["sku_id"] != "MISC_ITEM":
        db.execute("UPDATE inventory SET stock_qty = stock_qty + ? WHERE store_id = ? AND sku_id = ?", (txn["qty"], store_id, txn["sku_id"]))
    elif txn["intent"] == "RETURN_REFUND" and txn["sku_id"] != "MISC_ITEM":
        clamp_fn = "GREATEST(0, stock_qty - ?)" if db.is_pg else "MAX(0, stock_qty - ?)"
        db.execute(f"UPDATE inventory SET stock_qty = {clamp_fn} WHERE store_id = ? AND sku_id = ?", (txn["qty"], store_id, txn["sku_id"]))

    db.commit()
    db.close()
    record_pilot_event(store_id=store_id, human_overrides_delta=1)
    return {
        "voided_txn_id": txn["id"], "store_id": store_id, "item_name": txn["item_name"],
        "amount": txn["amount"], "customer_name": txn["customer_name"], "customer_balance_after": customer_after,
    }


def get_closing_summary(weather: str = "Normal", store_id: str = DEFAULT_STORE_ID) -> Dict:
    db = _get_conn()
    txns = db.fetchall("SELECT * FROM transactions WHERE store_id = ? AND is_voided = 0", (store_id,))
    lost = db.fetchall("SELECT * FROM lost_sales WHERE store_id = ?", (store_id,))
    custs = db.fetchall("SELECT * FROM customers WHERE store_id = ?", (store_id,))
    low_stock = db.fetchall(
        "SELECT * FROM inventory WHERE store_id = ? AND stock_qty <= reorder_level AND sku_id != 'MISC_ITEM'",
        (store_id,),
    )
    db.close()

    total_sales = cash_sales = upi_sales = new_udhaar = udhaar_repaid = 0.0
    hour_counts: Dict[int, int] = {}

    for t in txns:
        h = int(t["hour_of_day"])
        hour_counts[h] = hour_counts.get(h, 0) + 1
        intent = t["intent"]
        if intent == "UDHAAR_REPAID":
            udhaar_repaid += float(t["paid_amount"])
        elif intent == "RETURN_REFUND":
            total_sales -= float(t["amount"])
            if float(t["paid_amount"]) < 0:
                cash_sales += float(t["paid_amount"])
        else:
            total_sales += float(t["amount"])
            if t["payment_mode"] in ("UPI", "SPLIT"):
                upi_sales += float(t["paid_amount"])
            elif t["payment_mode"] == "CASH":
                cash_sales += float(t["paid_amount"])
            if float(t["credit_amount"]) > 0:
                new_udhaar += float(t["credit_amount"])

    for l in lost:
        h = int(l["hour_of_day"])
        hour_counts[h] = hour_counts.get(h, 0) + 1

    peak_hour_label = "No rush recorded yet"
    if hour_counts:
        peak_h = max(hour_counts, key=hour_counts.get)
        peak_hour_label = f"{peak_h:02d}:00–{(peak_h + 1) % 24:02d}:00 ({hour_counts[peak_h]} interactions)"

    return {
        "store_id": store_id,
        "total_sales": round(total_sales, 2),
        "cash_sales": round(cash_sales, 2),
        "upi_sales": round(upi_sales, 2),
        "new_udhaar": round(new_udhaar, 2),
        "udhaar_repaid": round(udhaar_repaid, 2),
        "net_today_udhaar": round(max(0.0, new_udhaar - udhaar_repaid), 2),
        "total_trapped_udhaar": round(sum(float(c["balance"]) for c in custs if float(c["balance"]) > 0), 2),
        "lost_sales_count": len([l for l in lost if l["reason"] == "STOCKOUT"]),
        "lost_sales_value": round(sum(float(l["est_lost_revenue"]) for l in lost if l["reason"] == "STOCKOUT"), 2),
        "lost_items": lost,
        "low_stock_items": low_stock,
        "peak_hour": peak_hour_label,
        "interaction_count": len(txns) + len(lost),
        "weather": weather,
    }


def export_gstr1_table12_csv(store_id: str = DEFAULT_STORE_ID) -> str:
    db = _get_conn()
    agg_expr = "STRING_AGG(DISTINCT item_name, ', ')" if db.is_pg else "GROUP_CONCAT(DISTINCT item_name)"
    rows = db.fetchall(
        f"""
        SELECT hsn, uqc, gst_rate,
               {agg_expr} AS descriptions,
               SUM(CASE WHEN intent = 'RETURN_REFUND' THEN -qty ELSE qty END) AS total_qty,
               SUM(CASE WHEN intent = 'RETURN_REFUND' THEN -amount ELSE amount END) AS total_value,
               SUM(taxable_value) AS taxable_value,
               SUM(cgst) AS cgst,
               SUM(sgst) AS sgst
        FROM transactions
        WHERE store_id = ? AND is_voided = 0 AND intent != 'UDHAAR_REPAID'
        GROUP BY hsn, uqc, gst_rate
        ORDER BY hsn ASC, gst_rate ASC
        """,
        (store_id,),
    )
    db.close()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "HSN", "Description", "UQC", "Total Quantity", "Total Value",
        "Rate(%)", "Taxable Value", "Integrated Tax Amount",
        "Central Tax Amount", "State/UT Tax Amount", "Cess Amount",
    ])
    for r in rows:
        writer.writerow([
            r["hsn"], (r["descriptions"] or "")[:60], r["uqc"],
            round(float(r["total_qty"] or 0.0), 2), round(float(r["total_value"] or 0.0), 2),
            round(float(r["gst_rate"] or 0.0), 2), round(float(r["taxable_value"] or 0.0), 2),
            0.00, round(float(r["cgst"] or 0.0), 2), round(float(r["sgst"] or 0.0), 2), 0.00,
        ])
    return output.getvalue()


def get_full_state(store_id: str = DEFAULT_STORE_ID) -> Dict:
    db = _get_conn()
    txns = db.fetchall("SELECT * FROM transactions WHERE store_id = ? ORDER BY id DESC LIMIT 50", (store_id,))
    custs = db.fetchall("SELECT * FROM customers WHERE store_id = ? ORDER BY balance DESC", (store_id,))
    lost = db.fetchall("SELECT * FROM lost_sales WHERE store_id = ? ORDER BY id DESC LIMIT 30", (store_id,))
    logs = db.fetchall("SELECT * FROM session_logs WHERE store_id = ? ORDER BY id DESC LIMIT 100", (store_id,))
    db.close()
    return {
        "store_id": store_id,
        "db_status": get_db_status(),
        "stores": list_stores(),
        "transactions": txns,
        "customers": custs,
        "lost_sales": lost,
        "session_logs": logs,
        "summary": get_closing_summary(store_id=store_id),
    }