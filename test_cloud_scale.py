import concurrent.futures
import json
import urllib.request

BASE = "https://kural-ai-gemini-610496103443.asia-south1.run.app"
STORES = ["store_1_chennai", "store_2_uttarkashi", "store_3_chennai_main", "store_4_uttarkashi"]

def post_sale(i: int):
    sid = STORES[i % len(STORES)]
    body = json.dumps({
        "transcript": "Aavin milk 1 packet 30 rupees UPI",
        "lang": "ta-IN" if "chennai" in sid else "hi-IN",
        "store_id": sid,
        "tts_enabled": False,
        "source": "scale_test",
    }).encode("utf-8")
    req = urllib.request.Request(f"{BASE}/api/voice-text", data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.status, sid

with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
    res = list(pool.map(post_sale, range(16)))

print(f"Live Cloud Run -> Cloud SQL writes: {sum(1 for s, _ in res if s == 200)}/16 HTTP 200")
with urllib.request.urlopen(f"{BASE}/api/pilot-retention", timeout=15) as r:
    report = json.loads(r.read().decode())
    print("Backend:", report["db_status"])
    for st in report["stores"]:
        print(f"  {st['store_id']}: {st['txns_logged']} txns | active_days={st['active_days']}")