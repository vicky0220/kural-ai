import asyncio
import json
import websockets

URL = "wss://kural-ai-gemini-610496103443.asia-south1.run.app/ws/gemini-live?store_id=store_1_chennai&lang=ta-IN"

async def main():
    async with websockets.connect(URL, open_timeout=20) as ws:
        ready = json.loads(await ws.recv())
        print("Connected:", ready.get("type"), "| model:", ready.get("model"), "| error:", ready.get("error"))
        if ready.get("type") != "live_ready":
            return

        # Test 1: Routine sale -> should call log_sale silently
        await ws.send(json.dumps({"type": "text", "text": "Aavin milk 1 packet 30 rupees UPI"}))
        for _ in range(10):
            try:
                msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=6.0))
                if msg["type"] == "audio":
                    print("  [AUDIO CHUNK]", len(msg["data"]), "b64 bytes")
                else:
                    print(" ", msg["type"], msg.get("tool", ""), msg.get("text", ""), msg.get("result", {}).get("status", ""))
            except asyncio.TimeoutError:
                break

asyncio.run(main())