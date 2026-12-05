import concurrent.futures
import ledger

ledger.init_db(force_reseed=True)
stores = [s["store_id"] for s in ledger.list_stores()]
print("Testing backend:", ledger.get_db_status())

def write_sale(idx: int):
    sid = stores[idx % len(stores)]
    return ledger.record_transaction(
        intent="SALE", item_name="Aavin Milk 500ml", sku_id="MILK_AAVIN_GRN",
        qty=1.0, amount=30.0, payment_mode="UPI", store_id=sid,
        raw_transcript=f"Concurrent txn #{idx} for {sid}",
    )

with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
    results = list(pool.map(write_sale, range(40)))

assert len(results) == 40, "Lost a write!"
for sid in stores:
    summary = ledger.get_closing_summary(store_id=sid)
    assert summary["total_sales"] == 300.0, f"Drift in {sid}: {summary['total_sales']}"
    print(f"  [OK] {sid}: ₹{summary['total_sales']} across 10 isolated UPI txns")

print("PASS: 40/40 concurrent multi-store writes verified with ₹0.00 drift!")
print("Retention snapshot:", ledger.get_pilot_retention_report()["total_txns_logged"], "txns tracked")