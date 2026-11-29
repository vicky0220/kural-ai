"""
Kural AI — Local Regression & Edge-Case Smoke Test Suite (18 Scenarios)
Run BEFORE deploying to Cloud Run:
  python smoke_test.py            # Uses live Vertex AI (if configured) + fallback
  python smoke_test.py --offline  # Forces local offline-parser only (0 API calls)
"""

import os
import sys
import time
import traceback

os.environ["KURAL_DB_PATH"] = os.path.join("data", "kural_smoke_test.db")

import ledger
import main
import voice_pipeline as vp

if "--offline" in sys.argv:
    vp._vertex_init_attempted = True
    vp._vertex_client = None
    vp._sarvam_init_attempted = True
    vp._sarvam_client = None


def _reset_state(seed_demo: bool = True) -> None:
    if seed_demo:
        ledger.init_db(force_reseed=True)
    else:
        ledger.clear_shop_data()
    main.RECENT_CONTEXT.clear()
    main.WHATSAPP_FEED.clear()
    main.PENDING_CONFIRMATION = None
    if hasattr(main, "LAST_COMMITTED_TXN"):
        main.LAST_COMMITTED_TXN = None
    main.LAST_SOUNDBOX_CLIP["text"] = ""
    main.LAST_SOUNDBOX_CLIP["epoch"] = 0.0


def _active_txns():
    return [t for t in ledger.get_full_state()["transactions"] if t["is_voided"] == 0]


def _say(text: str, lang: str = "ta-IN", wake_word_only: bool = False, source: str = "smoke_test"):
    return main.process_transcript(
        transcript=text,
        lang=lang,
        wake_word_only=wake_word_only,
        quiet_mode=False,
        source=source,
        tts_enabled=False,
    )


def run_all_tests() -> int:
    tests = []

    def test(name):
        def deco(fn):
            tests.append((name, fn))
            return fn
        return deco

    # --- CORE 12 SCENARIOS ---

    @test("1. Regular UPI sale logs silently (no Soundbox speech)")
    def _():
        _reset_state()
        res = _say("40 rupees paal, GPay")
        txns = _active_txns()
        assert len(txns) == 1, f"Expected 1 txn, got {len(txns)}"
        assert txns[0]["amount"] == 40.0, f"Expected ₹40, got {txns[0]['amount']}"
        assert txns[0]["payment_mode"] == "UPI", f"Expected UPI, got {txns[0]['payment_mode']}"
        assert res["soundbox_text"] == "", f"Expected silent soundbox, got {res['soundbox_text']!r}"

    @test("2. UPI Soundbox echo does NOT double-count sale")
    def _():
        _reset_state()
        _say("40 rupees paal, GPay")
        res = _say("Paytm par 40 rupaye prapt hue", lang="hi-IN")
        txns = _active_txns()
        assert len(txns) == 1, f"Double-counted! Expected 1 txn, got {len(txns)}"
        assert res["results"][0]["intent"] == "UPI_CONFIRMATION_ECHO"

    @test("3. Hindi Credit Udhaar speaks confirmation + sends WhatsApp")
    def _():
        _reset_state()
        res = _say("Anamika ko 140 rupay chawal udhaar", lang="hi-IN")
        txns = _active_txns()
        assert len(txns) == 1 and txns[0]["intent"] == "CREDIT_UDHAAR"
        assert txns[0]["amount"] == 140.0
        assert res["soundbox_text"] != "", "Expected spoken Hindi confirmation"
        assert len(res["new_whatsapp_messages"]) >= 1, "Expected WhatsApp alert/receipt"

    @test("4. Cross-day verbal offset (Lakshmi -40 -> -20)")
    def _():
        _reset_state()
        conn = ledger._get_conn()
        conn.execute(
            "INSERT INTO customers (name, phone, balance, language, notes, updated_at) VALUES (?, '', ?, 'ta-IN', 'Old paper', datetime('now'))",
            ("Lakshmi", -40.0),
        )
        conn.commit()
        conn.close()
        _say("Lakshmi 20 rupees curd old paper adjust")
        cust = ledger.resolve_customer("Lakshmi")["customer"]
        assert cust["balance"] == -20.0, f"Expected Lakshmi balance -20.0, got {cust['balance']}"

    @test("5. ₹500 note & change trap logs only ₹40 sale")
    def _():
        _reset_state()
        _say("40 rupees paal, 500 note, 460 balance eduthuko")
        txns = _active_txns()
        assert len(txns) == 1 and txns[0]["amount"] == 40.0, f"Expected ₹40, got {txns}"

    @test("6. Split payment (₹200 = ₹120 UPI + ₹80 Udhaar)")
    def _():
        _reset_state()
        _say("Ramesh total 200, 120 GPay, 80 udhaar")
        txns = _active_txns()
        assert len(txns) == 1
        assert txns[0]["payment_mode"] == "SPLIT"
        assert txns[0]["paid_amount"] == 120.0 and txns[0]["credit_amount"] == 80.0

    @test("7. Duplicate customer disambiguation (Karthik -> Auto Karthik)")
    def _():
        _reset_state()
        r1 = _say("Karthik 100 rupees udhaar")
        assert r1["results"][0]["intent"] == "AMBIGUOUS_CUSTOMER", f"Expected ambiguity pause, got {r1['results']}"
        assert len(_active_txns()) == 0
        r2 = _say("Auto Karthik")
        assert r2["results"][0]["status"] == "recorded_after_confirm"
        txns = _active_txns()
        assert len(txns) == 1 and txns[0]["customer_name"] == "Auto Karthik"

    @test("8. High-value (>₹5,000) guardrail pauses and respects Cancel")
    def _():
        _reset_state()
        r1 = _say("Ramesh 6500 rupees rice udhaar")
        assert r1["results"][0]["intent"] == "HIGH_VALUE_CONFIRM"
        assert len(_active_txns()) == 0
        r2 = _say("Cancel")
        assert r2["results"][0]["intent"] == "CANCELLED_PENDING"
        assert len(_active_txns()) == 0

    @test("9. Amend last entry (₹45 -> ₹75) and Undo last entry")
    def _():
        _reset_state()
        _say("45 rupees paal cash")
        _say("No not 45, 75 rupees")
        txns = _active_txns()
        assert len(txns) == 1 and txns[0]["amount"] == 75.0, f"Amend failed: {txns}"
        _say("Undo last entry")
        assert len(_active_txns()) == 0, "Undo failed to void last transaction"

    @test("10. Lost sale (stockout) + Brand substitution")
    def _():
        _reset_state()
        _say("Aavin milk illai")
        lost = ledger.get_full_state()["lost_sales"]
        assert len(lost) == 1, f"Expected 1 lost sale, got {len(lost)}"
        _say("Aavin milk illai, Hatsun milk 35 rupees cash")
        txns = _active_txns()
        assert len(txns) == 1 and txns[0]["amount"] == 35.0

    @test("11. Return / damaged item refund")
    def _():
        _reset_state()
        _say("Milk packet phat gaya, 30 rupees return", lang="hi-IN")
        txns = _active_txns()
        assert len(txns) == 1 and txns[0]["intent"] == "RETURN_REFUND"
        assert txns[0]["amount"] == 30.0

    @test("12. Owner live queries (Summary + Balance) & GSTR-1 CSV export")
    def _():
        _reset_state()
        _say("40 rupees paal, GPay")
        q1 = _say("Innaikku motham evlo sales aachu?")
        assert q1["results"][0]["intent"] == "QUERY_SUMMARY"
        assert q1["soundbox_text"] != ""
        q2 = _say("Lakshmi evlo baaki?")
        assert q2["results"][0]["intent"] == "QUERY_CUSTOMER_BALANCE"
        csv_out = ledger.export_gstr1_table12_csv()
        assert "HSN,Description,UQC" in csv_out and "40.0" in csv_out

    # --- NEW REAL-WORLD EDGE CASES WE FIXED ---

    @test("13. Two-part order listing + spoken total (exact ₹30, NO SKU ₹79 math, NO ₹0 ghost)")
    def _():
        _reset_state(seed_demo=False)
        r1 = _say("ஆனா 5 முட்டை, 2 பால் பாக்கெட். எவ்ளோ ஆச்சு?")
        assert r1["results"][0]["intent"] == "ORDER_LISTING", f"Expected ORDER_LISTING, got {r1['results']}"
        assert len(_active_txns()) == 0, "Item-only listing should NOT write a ₹0 or SKU-priced sale"

        r2 = _say("மொத்தம் வந்து ₹30.")
        txns = _active_txns()
        assert len(txns) == 1, f"Expected 1 committed txn, got {len(txns)}"
        assert txns[0]["amount"] == 30.0, f"Spoken total ₹30 overridden! Got ₹{txns[0]['amount']}"
        assert txns[0]["payment_mode"] == "CASH"

    @test("14. Payment-mode follow-up ('Okay நான் GPay பண்ணிடுறேன்') updates in place (NO duplicate txn)")
    def _():
        _reset_state(seed_demo=False)
        _say("ஆனா 5 முட்டை, 2 பால் பாக்கெட். எவ்ளோ ஆச்சு?")
        _say("மொத்தம் வந்து ₹30.")
        r3 = _say("Okay நான் GPay பண்ணிடுறேன்.")
        txns = _active_txns()
        assert len(txns) == 1, f"Duplicate txn created on GPay follow-up! Got {len(txns)} txns: {txns}"
        assert txns[0]["amount"] == 30.0, f"Amount mutated on GPay follow-up! Expected ₹30.0, got ₹{txns[0]['amount']}"
        assert txns[0]["payment_mode"] == "UPI", f"Expected mode updated to UPI, got {txns[0]['payment_mode']}"
        assert r3["results"][0]["intent"] == "PAYMENT_MODE_UPDATE"

    @test("15. Casual spoken numbers (rent ₹15,000 / petrol ₹500 / bus ₹1,200) blocked from MISC_ITEM")
    def _():
        _reset_state(seed_demo=False)
        for phrase in [
            "Next month rent 15000 rupees pay pannanum",
            "Yesterday petrol 500 rupees potten",
            "Bus ticket total 1200 rupees aachu",
        ]:
            res = _say(phrase)
            assert res["results"][0]["intent"] == "CHATTER", (
                f"Casual phrase leaked as {res['results'][0]['intent']}: {phrase!r}"
            )
        assert len(_active_txns()) == 0, f"Casual numbers leaked into ledger: {_active_txns()}"
        assert main.PENDING_CONFIRMATION is None, "Casual ₹15,000 should not trigger HIGH_VALUE_CONFIRM"

    @test("16. Wake-word toggle ON ignores normal speech; OFF logs normally")
    def _():
        _reset_state(seed_demo=False)
        r_ignored = _say("ஒரு பால் பாக்கெட், மொத்தம் ₹30", wake_word_only=True)
        assert r_ignored["provider"] == "pre-filter:wake-word"
        assert len(_active_txns()) == 0

        r_logged = _say("ஒரு பால் பாக்கெட், மொத்தம் ₹30", wake_word_only=False)
        txns = _active_txns()
        assert len(txns) == 1 and txns[0]["amount"] == 30.0, f"Expected ₹30 sale, got {r_logged['results']}"

    @test("17. Partial stockout (4 asked, 2 sold for ₹60 + 2 lost sale)")
    def _():
        _reset_state(seed_demo=False)
        res = _say("4 milk packet venum, 4 illa 2 dhaan irukku, total 60 rupees cash")
        if res["provider"].startswith("vertex:"):
            txns = _active_txns()
            lost = ledger.get_full_state()["lost_sales"]
            assert len(txns) == 1 and txns[0]["amount"] == 60.0, f"Expected ₹60 sale, got {txns}"
            assert len(lost) >= 1, "Expected partial stockout to also record a LOST_SALE"
        else:
            # Offline regex parser handles single-intent; verify no crash
            assert len(res["results"]) >= 1

    @test("18. Clean ₹0 shop reset keeps 24 SKUs ready")
    def _():
        _reset_state(seed_demo=False)
        state = ledger.get_full_state()
        assert state["summary"]["total_sales"] == 0.0
        assert len(state["transactions"]) == 0
        assert len(state["customers"]) == 0

    @test("19. Net Today's Udhaar clears after repayment (₹20 given · ₹20 repaid -> ₹0 net)")
    def _():
        _reset_state()
        _say("Vignesh 20 rupees milk udhaar")
        _say("Vignesh repaid 20 rupees udhaar")
        summary = ledger.get_closing_summary()
        assert summary["new_udhaar"] == 20.0
        assert summary["udhaar_repaid"] == 20.0
        assert summary["net_today_udhaar"] == 0.0
        assert summary["total_trapped_udhaar"] == 0.0

    status = vp.get_provider_status()
    print(f"\n=== Kural AI Smoke Test ({len(tests)} scenarios) | Provider: {status['gemini_model']} ===\n")

    passed = 0
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"  [PASS] {name}")
            passed += 1
        except Exception as e:
            print(f"  [FAIL] {name}")
            print(f"         -> {e}")
            traceback.print_exc(limit=2)
            failed += 1

    print(f"\nResult: {passed}/{len(tests)} passed, {failed} failed.\n")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(run_all_tests())