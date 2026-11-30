"""
Kural AI — Pure-Python Deterministic Accounting, Guardrails & GSTR-1 Engine
Zero LLM arithmetic. SQLite in WAL mode with safe schema migration and auto-seeding.
"""

import csv
import io
import os
import sqlite3
from datetime import datetime
from datetime import timezone as _kural_tz, timedelta as _kural_td
_IST = _kural_tz(_kural_td(hours=5, minutes=30))
from typing import Dict, List, Optional, Tuple

import kirana_kb as kb

DB_PATH = os.getenv("KURAL_DB_PATH", os.path.join("data", "kural.db"))


def _get_conn() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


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


def init_db(force_reseed: bool = False) -> None:
    """Create schema, run safe column migrations, and seed SKUs + duplicate-Karthik demo customers at ₹0."""
    conn = _get_conn()
    cur = conn.cursor()

    cur.executescript(
        """
        CREATE TABLE IF NOT EXISTS inventory (
            sku_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            tamil_name TEXT,
            hindi_name TEXT,
            hsn TEXT NOT NULL,
            uqc TEXT NOT NULL,
            gst_rate REAL NOT NULL,
            default_price REAL NOT NULL,
            stock_qty REAL NOT NULL,
            reorder_level REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS customers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            phone TEXT DEFAULT '',
            balance REAL NOT NULL DEFAULT 0.0,
            language TEXT NOT NULL DEFAULT 'ta-IN',
            notes TEXT DEFAULT '',
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            hour_of_day INTEGER NOT NULL,
            intent TEXT NOT NULL,
            customer_name TEXT DEFAULT '',
            sku_id TEXT DEFAULT 'MISC_ITEM',
            item_name TEXT NOT NULL,
            qty REAL NOT NULL DEFAULT 1.0,
            amount REAL NOT NULL DEFAULT 0.0,
            paid_amount REAL NOT NULL DEFAULT 0.0,
            credit_amount REAL NOT NULL DEFAULT 0.0,
            payment_mode TEXT NOT NULL DEFAULT 'CASH',
            hsn TEXT NOT NULL DEFAULT '2106',
            uqc TEXT NOT NULL DEFAULT 'PCS',
            gst_rate REAL NOT NULL DEFAULT 0.0,
            taxable_value REAL NOT NULL DEFAULT 0.0,
            cgst REAL NOT NULL DEFAULT 0.0,
            sgst REAL NOT NULL DEFAULT 0.0,
            raw_transcript TEXT DEFAULT '',
            weather TEXT DEFAULT 'Normal',
            occasion TEXT DEFAULT 'Regular',
            is_voided INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS lost_sales (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            hour_of_day INTEGER NOT NULL,
            sku_id TEXT DEFAULT 'MISC_ITEM',
            item_name TEXT NOT NULL,
            qty REAL NOT NULL DEFAULT 1.0,
            est_lost_revenue REAL NOT NULL DEFAULT 0.0,
            reason TEXT NOT NULL DEFAULT 'STOCKOUT',
            raw_transcript TEXT DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS session_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            source TEXT NOT NULL,
            language TEXT DEFAULT 'ta-IN',
            transcript TEXT DEFAULT '',
            english_transcript TEXT DEFAULT '',
            intent TEXT DEFAULT '',
            action_taken TEXT DEFAULT '',
            provider TEXT DEFAULT 'offline'
        );
        """
    )

    # Safe migration for existing SQLite databases missing english_transcript
    cols = [r[1] for r in cur.execute("PRAGMA table_info(session_logs)").fetchall()]
    if "english_transcript" not in cols:
        cur.execute("ALTER TABLE session_logs ADD COLUMN english_transcript TEXT DEFAULT ''")

    if force_reseed:
        cur.executescript(
            """
            DELETE FROM transactions;
            DELETE FROM lost_sales;
            DELETE FROM session_logs;
            DELETE FROM customers;
            DELETE FROM inventory;
            """
        )

    if cur.execute("SELECT COUNT(*) FROM inventory").fetchone()[0] == 0:
        for s in kb.SKUS:
            cur.execute(
                """
                INSERT INTO inventory (sku_id, name, tamil_name, hindi_name, hsn, uqc, gst_rate, default_price, stock_qty, reorder_level)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    s["sku_id"], s["name"], s["tamil_name"], s["hindi_name"],
                    s["hsn"], s["uqc"], s["gst_rate"], s["default_price"],
                    s["stock_qty"], s["reorder_level"],
                ),
            )

    now_iso = datetime.now(_IST).isoformat(timespec="seconds")
    if cur.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 0:
        demo_karthiks = [
            ("Karthik (2nd Street)", "", 0.0, "ta-IN", "Demo duplicate-name check"),
            ("Auto Karthik", "", 0.0, "ta-IN", "Demo duplicate-name check"),
        ]
        for name, phone, balance, lang_code, notes in demo_karthiks:
            cur.execute(
                """
                INSERT INTO customers (name, phone, balance, language, notes, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (name, phone, balance, lang_code, notes, now_iso),
            )

    conn.commit()
    conn.close()


def clear_shop_data() -> None:
    """
    Wipe all transactions, lost sales, logs, and customers to ₹0 for a clean
    real-shop counter test, while keeping the 24 Kirana SKUs ready in inventory.
    """
    conn = _get_conn()
    cur = conn.cursor()
    cur.executescript(
        """
        DELETE FROM transactions;
        DELETE FROM lost_sales;
        DELETE FROM session_logs;
        DELETE FROM customers;
        DELETE FROM inventory;
        """
    )
    for s in kb.SKUS:
        cur.execute(
            """
            INSERT INTO inventory (sku_id, name, tamil_name, hindi_name, hsn, uqc, gst_rate, default_price, stock_qty, reorder_level)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                s["sku_id"], s["name"], s["tamil_name"], s["hindi_name"],
                s["hsn"], s["uqc"], s["gst_rate"], s["default_price"],
                s["stock_qty"], s["reorder_level"],
            ),
        )
    conn.commit()
    conn.close()


def log_session_event(
    source: str,
    transcript: str,
    intent: str,
    action_taken: str,
    language: str = "ta-IN",
    provider: str = "offline",
    english_transcript: str = "",
) -> None:
    """Persist every counter utterance & decision for post-shop-test review."""
    conn = _get_conn()
    conn.execute(
        """
        INSERT INTO session_logs (ts, source, language, transcript, english_transcript, intent, action_taken, provider)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            datetime.now(_IST).isoformat(timespec="seconds"),
            source, language, transcript, english_transcript, intent, action_taken, provider,
        ),
    )
    conn.commit()
    conn.close()


def resolve_customer(name_query: str) -> Dict:
    """
    Resolve a spoken customer name against SQLite:
    - exact match -> {"status": "exact", "customer": {...}}
    - multiple partial matches (e.g., 'Karthik') -> {"status": "ambiguous", "matches": [...]}
    - zero matches -> {"status": "new", "name": name_query}
    """
    cleaned = (name_query or "").strip()
    if not cleaned:
        return {"status": "none", "customer": None}

    conn = _get_conn()
    rows = [dict(r) for r in conn.execute("SELECT * FROM customers").fetchall()]
    conn.close()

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


def _ensure_customer(conn: sqlite3.Connection, name: str, language: str = "ta-IN") -> Dict:
    row = conn.execute("SELECT * FROM customers WHERE LOWER(name) = LOWER(?)", (name,)).fetchone()
    if row:
        return dict(row)
    now_iso = datetime.now(_IST).isoformat(timespec="seconds")
    conn.execute(
        "INSERT INTO customers (name, phone, balance, language, notes, updated_at) VALUES (?, '', 0.0, ?, 'Added by voice', ?)",
        (name.title(), language, now_iso),
    )
    row = conn.execute("SELECT * FROM customers WHERE LOWER(name) = LOWER(?)", (name,)).fetchone()
    return dict(row)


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
) -> Dict:
    """
    Deterministically record a sale, udhaar, repayment, offset, substitution, or return.
    Updates customer balance and inventory stock atomically in SQLite.
    """
    conn = _get_conn()
    cur = conn.cursor()
    now = datetime.now(_IST)
    now_iso = now.isoformat(timespec="seconds")

    sku_row = cur.execute("SELECT * FROM inventory WHERE sku_id = ?", (sku_id,)).fetchone()
    sku = dict(sku_row) if sku_row else kb.get_sku_by_id("MISC_ITEM")

    amount = round(float(amount), 2)
    qty = round(float(qty), 3) if qty and qty > 0 else 1.0

    # Derive paid_amount vs credit_amount deterministically (never let LLM break math)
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
        paid_amount = 0.0
        credit_amount = amount
        payment_mode = "CREDIT"
    elif intent == "OFFSET_ADJUSTMENT":
        paid_amount = 0.0
        credit_amount = amount  # adds to negative balance: -40 + 20 = -20
        payment_mode = "OFFSET"
    elif intent == "UDHAAR_REPAID":
        paid_amount = amount
        credit_amount = -amount
    elif intent == "RETURN_REFUND":
        if customer_name and payment_mode == "CREDIT":
            paid_amount = 0.0
            credit_amount = -amount
        else:
            paid_amount = -amount
            credit_amount = 0.0
    else:
        paid_amount = amount
        credit_amount = 0.0

    # GST applies only to outward goods supply (not debt repayment)
    if intent == "UDHAAR_REPAID":
        taxable, cgst, sgst = 0.0, 0.0, 0.0
        gst_rate = 0.0
    else:
        sign = -1.0 if intent == "RETURN_REFUND" else 1.0
        taxable, cgst, sgst = _compute_gst_split(amount, sku["gst_rate"])
        taxable, cgst, sgst = round(sign * taxable, 2), round(sign * cgst, 2), round(sign * sgst, 2)
        gst_rate = sku["gst_rate"]

    customer_before = None
    customer_after = None
    final_customer_name = ""
    if customer_name:
        cust = _ensure_customer(conn, customer_name, language)
        final_customer_name = cust["name"]
        customer_before = round(float(cust["balance"]), 2)
        customer_after = round(customer_before + credit_amount, 2)
        cur.execute(
            "UPDATE customers SET balance = ?, updated_at = ? WHERE id = ?",
            (customer_after, now_iso, cust["id"]),
        )

    low_stock_alert = False
    new_stock = None
    if intent in ("SALE", "CREDIT_UDHAAR", "OFFSET_ADJUSTMENT", "BRAND_SUBSTITUTION") and sku["sku_id"] != "MISC_ITEM":
        new_stock = max(0.0, round(float(sku["stock_qty"]) - qty, 3))
        cur.execute("UPDATE inventory SET stock_qty = ? WHERE sku_id = ?", (new_stock, sku["sku_id"]))
        low_stock_alert = new_stock <= float(sku["reorder_level"])
    elif intent == "RETURN_REFUND" and sku["sku_id"] != "MISC_ITEM":
        new_stock = round(float(sku["stock_qty"]) + qty, 3)
        cur.execute("UPDATE inventory SET stock_qty = ? WHERE sku_id = ?", (new_stock, sku["sku_id"]))

    cur.execute(
        """
        INSERT INTO transactions (
            ts, hour_of_day, intent, customer_name, sku_id, item_name, qty,
            amount, paid_amount, credit_amount, payment_mode,
            hsn, uqc, gst_rate, taxable_value, cgst, sgst,
            raw_transcript, weather, occasion, is_voided
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
        """,
        (
            now_iso, now.hour, intent, final_customer_name, sku["sku_id"], item_name or sku["name"], qty,
            amount, paid_amount, credit_amount, payment_mode,
            sku["hsn"], sku["uqc"], gst_rate, taxable, cgst, sgst,
            raw_transcript, weather, occasion,
        ),
    )
    txn_id = cur.lastrowid
    conn.commit()
    conn.close()

    return {
        "txn_id": txn_id,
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


def record_lost_sale(
    item_name: str,
    sku_id: str = "MISC_ITEM",
    qty: float = 1.0,
    est_lost_revenue: Optional[float] = None,
    reason: str = "STOCKOUT",
    raw_transcript: str = "",
) -> Dict:
    """Silently log an unmet customer demand or stockout substitution."""
    sku = kb.get_sku_by_id(sku_id)
    qty = round(float(qty), 3) if qty and qty > 0 else 1.0
    if est_lost_revenue is None or est_lost_revenue <= 0:
        est_lost_revenue = round(float(sku["default_price"]) * qty, 2)
    else:
        est_lost_revenue = round(float(est_lost_revenue), 2)

    now = datetime.now(_IST)
    conn = _get_conn()
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO lost_sales (ts, hour_of_day, sku_id, item_name, qty, est_lost_revenue, reason, raw_transcript)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (now.isoformat(timespec="seconds"), now.hour, sku["sku_id"], item_name or sku["name"], qty, est_lost_revenue, reason, raw_transcript),
    )
    lost_id = cur.lastrowid
    conn.commit()
    conn.close()

    return {
        "lost_id": lost_id,
        "item_name": item_name or sku["name"],
        "sku_id": sku["sku_id"],
        "qty": qty,
        "est_lost_revenue": est_lost_revenue,
        "reason": reason,
    }


def amend_last_transaction(
    new_amount: Optional[float] = None,
    new_qty: Optional[float] = None,
    new_payment_mode: Optional[str] = None,
    new_paid_amount: Optional[float] = None,
    new_credit_amount: Optional[float] = None,
    new_customer_name: Optional[str] = None,
) -> Optional[Dict]:
    """
    Update the most recent non-voided transaction in place (e.g., ₹45 -> ₹75 or split payment fix).
    Recalculates customer balance and GST cleanly with zero duplicate rows.
    """
    conn = _get_conn()
    cur = conn.cursor()
    row = cur.execute("SELECT * FROM transactions WHERE is_voided = 0 ORDER BY id DESC LIMIT 1").fetchone()
    if not row:
        conn.close()
        return None

    txn = dict(row)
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
        updated_paid = 0.0
        updated_credit = updated_amount
    elif txn["intent"] == "UDHAAR_REPAID":
        updated_paid = updated_amount
        updated_credit = -updated_amount
    else:
        updated_paid = updated_amount
        updated_credit = 0.0

    if txn["intent"] == "UDHAAR_REPAID":
        taxable, cgst, sgst = 0.0, 0.0, 0.0
    else:
        taxable, cgst, sgst = _compute_gst_split(updated_amount, float(txn["gst_rate"]))

    customer_after = None
    if updated_cust:
        delta = round(updated_credit - old_credit, 2)
        cust = _ensure_customer(conn, updated_cust)
        customer_after = round(float(cust["balance"]) + delta, 2)
        cur.execute(
            "UPDATE customers SET balance = ?, updated_at = ? WHERE id = ?",
            (customer_after, datetime.now(_IST).isoformat(timespec="seconds"), cust["id"]),
        )
        updated_cust = cust["name"]

    cur.execute(
        """
        UPDATE transactions
        SET amount = ?, qty = ?, paid_amount = ?, credit_amount = ?, payment_mode = ?,
            customer_name = ?, taxable_value = ?, cgst = ?, sgst = ?
        WHERE id = ?
        """,
        (updated_amount, updated_qty, updated_paid, updated_credit, updated_mode, updated_cust, taxable, cgst, sgst, txn["id"]),
    )
    conn.commit()
    conn.close()

    return {
        "txn_id": txn["id"],
        "item_name": txn["item_name"],
        "old_amount": old_amount,
        "new_amount": updated_amount,
        "customer_name": updated_cust,
        "customer_balance_after": customer_after,
        "payment_mode": updated_mode,
    }


def void_transaction_by_id(txn_id: int) -> bool:
    """Void a specific committed transaction in place (used when converting CASH sale -> CREDIT_UDHAAR)."""
    conn = _get_conn()
    cur = conn.cursor()
    cur.execute("UPDATE transactions SET is_voided = 1 WHERE id = ? AND is_voided = 0", (txn_id,))
    changed = cur.rowcount > 0
    conn.commit()
    conn.close()
    return changed


def update_transaction_payment_mode(txn_id: int, new_mode: str) -> Optional[Dict]:
    """
    Update ONLY the payment_mode (e.g. CASH -> UPI) of a recently committed transaction in place.
    Preserves the exact spoken bill amount and prevents duplicate rows.
    """
    mode = (new_mode or "UPI").upper()
    conn = _get_conn()
    cur = conn.cursor()
    row = cur.execute(
        "SELECT id, item_name, amount, payment_mode FROM transactions WHERE id = ? AND is_voided = 0",
        (txn_id,),
    ).fetchone()
    if not row:
        conn.close()
        return None

    txn = dict(row)
    old_mode = txn["payment_mode"]
    cur.execute("UPDATE transactions SET payment_mode = ? WHERE id = ?", (mode, txn["id"]))
    conn.commit()
    conn.close()
    return {
        "txn_id": txn["id"],
        "item_name": txn["item_name"],
        "amount": txn["amount"],
        "old_mode": old_mode,
        "payment_mode": mode,
    }


def reconcile_upi_echo(amount: Optional[float] = None) -> Optional[Dict]:
    """
    When Paytm/GPay Soundbox announces '₹40 received', tag the matching recent sale as UPI
    instead of logging a duplicate sale.
    """
    conn = _get_conn()
    cur = conn.cursor()
    if amount is not None and amount > 0:
        row = cur.execute(
            "SELECT * FROM transactions WHERE is_voided = 0 AND ABS(amount - ?) < 0.01 ORDER BY id DESC LIMIT 1",
            (float(amount),),
        ).fetchone()
    else:
        row = cur.execute("SELECT * FROM transactions WHERE is_voided = 0 ORDER BY id DESC LIMIT 1").fetchone()

    if not row:
        conn.close()
        return None

    txn = dict(row)
    cur.execute("UPDATE transactions SET payment_mode = 'UPI' WHERE id = ?", (txn["id"],))
    conn.commit()
    conn.close()
    return {"txn_id": txn["id"], "amount": txn["amount"], "item_name": txn["item_name"], "status": "reconciled_upi"}


def undo_last_transaction() -> Optional[Dict]:
    """Void the latest active transaction and restore customer balance + stock cleanly."""
    conn = _get_conn()
    cur = conn.cursor()
    row = cur.execute("SELECT * FROM transactions WHERE is_voided = 0 ORDER BY id DESC LIMIT 1").fetchone()
    if not row:
        conn.close()
        return None

    txn = dict(row)
    cur.execute("UPDATE transactions SET is_voided = 1 WHERE id = ?", (txn["id"],))

    customer_after = None
    if txn["customer_name"] and float(txn["credit_amount"]) != 0.0:
        cust = cur.execute("SELECT * FROM customers WHERE name = ?", (txn["customer_name"],)).fetchone()
        if cust:
            customer_after = round(float(cust["balance"]) - float(txn["credit_amount"]), 2)
            cur.execute(
                "UPDATE customers SET balance = ?, updated_at = ? WHERE id = ?",
                (customer_after, datetime.now(_IST).isoformat(timespec="seconds"), cust["id"]),
            )

    if txn["intent"] in ("SALE", "CREDIT_UDHAAR", "OFFSET_ADJUSTMENT", "BRAND_SUBSTITUTION") and txn["sku_id"] != "MISC_ITEM":
        cur.execute("UPDATE inventory SET stock_qty = stock_qty + ? WHERE sku_id = ?", (txn["qty"], txn["sku_id"]))
    elif txn["intent"] == "RETURN_REFUND" and txn["sku_id"] != "MISC_ITEM":
        cur.execute("UPDATE inventory SET stock_qty = MAX(0, stock_qty - ?) WHERE sku_id = ?", (txn["qty"], txn["sku_id"]))

    conn.commit()
    conn.close()
    return {
        "voided_txn_id": txn["id"],
        "item_name": txn["item_name"],
        "amount": txn["amount"],
        "customer_name": txn["customer_name"],
        "customer_balance_after": customer_after,
    }


def get_closing_summary(weather: str = "Normal") -> Dict:
    """Compute exact 9 PM closing metrics for the Owner WhatsApp Digest."""
    conn = _get_conn()
    txns = [dict(r) for r in conn.execute("SELECT * FROM transactions WHERE is_voided = 0").fetchall()]
    lost = [dict(r) for r in conn.execute("SELECT * FROM lost_sales").fetchall()]
    custs = [dict(r) for r in conn.execute("SELECT * FROM customers").fetchall()]
    low_stock = [
        dict(r)
        for r in conn.execute("SELECT * FROM inventory WHERE stock_qty <= reorder_level AND sku_id != 'MISC_ITEM'").fetchall()
    ]
    conn.close()

    total_sales = 0.0
    cash_sales = 0.0
    upi_sales = 0.0
    new_udhaar = 0.0
    udhaar_repaid = 0.0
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
            if t["payment_mode"] == "UPI":
                upi_sales += float(t["paid_amount"])
            elif t["payment_mode"] == "CASH":
                cash_sales += float(t["paid_amount"])
            elif t["payment_mode"] == "SPLIT":
                upi_sales += float(t["paid_amount"])
            if float(t["credit_amount"]) > 0:
                new_udhaar += float(t["credit_amount"])

    for l in lost:
        h = int(l["hour_of_day"])
        hour_counts[h] = hour_counts.get(h, 0) + 1

    peak_hour_label = "No rush recorded yet"
    if hour_counts:
        peak_h = max(hour_counts, key=hour_counts.get)
        peak_end = (peak_h + 1) % 24
        peak_hour_label = f"{peak_h:02d}:00–{peak_end:02d}:00 ({hour_counts[peak_h]} interactions)"

    total_trapped_udhaar = round(sum(float(c["balance"]) for c in custs if float(c["balance"]) > 0), 2)
    lost_value = round(sum(float(l["est_lost_revenue"]) for l in lost if l["reason"] == "STOCKOUT"), 2)

    return {
        "total_sales": round(total_sales, 2),
        "cash_sales": round(cash_sales, 2),
        "upi_sales": round(upi_sales, 2),
        "new_udhaar": round(new_udhaar, 2),
        "udhaar_repaid": round(udhaar_repaid, 2),
        "net_today_udhaar": round(max(0.0, new_udhaar - udhaar_repaid), 2),
        "total_trapped_udhaar": total_trapped_udhaar,
        "lost_sales_count": len([l for l in lost if l["reason"] == "STOCKOUT"]),
        "lost_sales_value": lost_value,
        "lost_items": lost,
        "low_stock_items": low_stock,
        "peak_hour": peak_hour_label,
        "interaction_count": len(txns) + len(lost),
        "weather": weather,
    }


def export_gstr1_table12_csv() -> str:
    """
    Generate a compliant GSTR-1 Table 12 (B2C HSN Summary) CSV string.
    Groups outward supplies by (4-digit HSN, UQC, GST Rate) with exact CGST + SGST split.
    """
    conn = _get_conn()
    rows = [
        dict(r)
        for r in conn.execute(
            """
            SELECT hsn, uqc, gst_rate,
                   GROUP_CONCAT(DISTINCT item_name) AS descriptions,
                   SUM(CASE WHEN intent = 'RETURN_REFUND' THEN -qty ELSE qty END) AS total_qty,
                   SUM(CASE WHEN intent = 'RETURN_REFUND' THEN -amount ELSE amount END) AS total_value,
                   SUM(taxable_value) AS taxable_value,
                   SUM(cgst) AS cgst,
                   SUM(sgst) AS sgst
            FROM transactions
            WHERE is_voided = 0 AND intent != 'UDHAAR_REPAID'
            GROUP BY hsn, uqc, gst_rate
            ORDER BY hsn ASC, gst_rate ASC
            """
        ).fetchall()
    ]
    conn.close()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "HSN", "Description", "UQC", "Total Quantity", "Total Value",
        "Rate(%)", "Taxable Value", "Integrated Tax Amount",
        "Central Tax Amount", "State/UT Tax Amount", "Cess Amount",
    ])
    for r in rows:
        writer.writerow([
            r["hsn"],
            (r["descriptions"] or "")[:60],
            r["uqc"],
            round(float(r["total_qty"] or 0.0), 2),
            round(float(r["total_value"] or 0.0), 2),
            round(float(r["gst_rate"] or 0.0), 2),
            round(float(r["taxable_value"] or 0.0), 2),
            0.00,
            round(float(r["cgst"] or 0.0), 2),
            round(float(r["sgst"] or 0.0), 2),
            0.00,
        ])
    return output.getvalue()


def get_full_state() -> Dict:
    """Return live snapshot of ledger, customers, lost sales, and logs for UI / session backup."""
    conn = _get_conn()
    txns = [dict(r) for r in conn.execute("SELECT * FROM transactions ORDER BY id DESC LIMIT 50").fetchall()]
    custs = [dict(r) for r in conn.execute("SELECT * FROM customers ORDER BY balance DESC").fetchall()]
    lost = [dict(r) for r in conn.execute("SELECT * FROM lost_sales ORDER BY id DESC LIMIT 30").fetchall()]
    logs = [dict(r) for r in conn.execute("SELECT * FROM session_logs ORDER BY id DESC LIMIT 100").fetchall()]
    conn.close()
    return {
        "transactions": txns,
        "customers": custs,
        "lost_sales": lost,
        "session_logs": logs,
        "summary": get_closing_summary(),
    }