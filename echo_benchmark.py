import json
import urllib.request

BASE = "https://kural-ai-gemini-610496103443.asia-south1.run.app"
STORE_ID = "store_2_uttarkashi"

# 18 realistic Tamil/Tanglish, Hindi/Hinglish & English counter cases + UPI Soundbox echoes
CASES = [
    # --- Real sales (baseline before echoes) ---
    ("Aavin milk 1 packet 30 rupees cash", "ta-IN", "SALE", 30.0, False),
    ("Paytm par 30 rupaye prapt hue", "hi-IN", "UPI_CONFIRMATION_ECHO", None, True),
    ("500 gram sugar 25 rupees UPI", "en-IN", "SALE", 25.0, False),
    ("Received 25 rupees on Google Pay", "en-IN", "UPI_CONFIRMATION_ECHO", None, True),
    ("Rendu packet thayir 40 roobai cash", "ta-IN", "SALE", 40.0, False),
    ("40 ரூபாய் பெறப்பட்டது PhonePe", "ta-IN", "UPI_CONFIRMATION_ECHO", None, True),
    ("Ek kilo chawal 65 rupaye UPI", "hi-IN", "SALE", 65.0, False),
    ("PhonePe par 65 rupaye prapt hue", "hi-IN", "UPI_CONFIRMATION_ECHO", None, True),
    ("Paytm par 120 rupaye prapt hue", "hi-IN", "UPI_CONFIRMATION_ECHO", None, True),
    ("GPay 85 rupees received", "en-IN", "UPI_CONFIRMATION_ECHO", None, True),
    # --- Udhaar, Change Trap & Guardrails ---
    ("Anamika 120 rupees toor dal udhaar", "hi-IN", "CREDIT_UDHAAR", 120.0, False),
    ("40 rupees paal, 500 note, 460 balance eduthuko", "ta-IN", "SALE", 40.0, False),
    ("Vengayam evlo kilo? 40 rupees", "ta-IN", "PRICE_INQUIRY", 0.0, False),
    ("House rent 15000 rupees paid today", "en-IN", "CHATTER", 0.0, False),
    ("Petrol 500 rupees full tank", "en-IN", "CHATTER", 0.0, False),
    ("Aavin green milk stock kaali illai", "ta-IN", "LOST_SALE", None, False),
]

def post_utterance(text: str, lang: str):
    body = json.dumps({
        "transcript": text,
        "lang": lang,
        "store_id": STORE_ID,
        "tts_enabled": False,
        "source": "echo_benchmark",
    }).encode("utf-8")
    req = urllib.request.Request(f"{BASE}/api/voice-text", data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode())

# Clear target store first
urllib.request.urlopen(urllib.request.Request(f"{BASE}/api/clear-shop?store_id={STORE_ID}", method="POST"), timeout=15)

echo_total = echo_passed = 0
intent_passed = amount_total = amount_passed = 0
rows = []

for text, lang, exp_intent, exp_amt, is_echo in CASES:
    res = post_utterance(text, lang)
    ev = (res.get("results") or [{}])[0]
    got_intent = ev.get("intent", "")
    got_amt = (ev.get("details") or {}).get("amount")

    ok_intent = got_intent == exp_intent
    if ok_intent:
        intent_passed += 1
    if is_echo:
        echo_total += 1
        if ok_intent:
            echo_passed += 1
    if exp_amt is not None and exp_amt > 0:
        amount_total += 1
        if got_amt is not None and abs(float(got_amt) - exp_amt) < 0.01:
            amount_passed += 1

    status = "PASS" if ok_intent else "FAIL"
    print(f"  [{status}] ({lang}) {text[:44]:44s} -> {got_intent} (exp {exp_intent})")
    rows.append({"transcript": text, "lang": lang, "expected": exp_intent, "got": got_intent, "amount": got_amt, "pass": ok_intent})

summary = {
    "store_id": STORE_ID,
    "upi_echo_rejection_pct": round((echo_passed / echo_total) * 100, 1) if echo_total else 0.0,
    "intent_accuracy_pct": round((intent_passed / len(CASES)) * 100, 1),
    "amount_accuracy_pct": round((amount_passed / amount_total) * 100, 1) if amount_total else 0.0,
    "echo_passed": f"{echo_passed}/{echo_total}",
    "intent_passed": f"{intent_passed}/{len(CASES)}",
    "amount_passed": f"{amount_passed}/{amount_total}",
}

with open("echo_benchmark_results.json", "w", encoding="utf-8") as f:
    json.dump({"summary": summary, "cases": rows}, f, indent=2, ensure_ascii=False)

print("\n=== BENCHMARK SUMMARY ===")
print(json.dumps(summary, indent=2))