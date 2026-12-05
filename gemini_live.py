"""
Kural AI — Gemini Live API Bidirectional Audio & Deterministic Tool Bridge
Streams 16kHz PCM audio to Gemini Live API (Vertex AI), enforces Silent-by-Default
via Proactive Audio + SILENT tool scheduling, and executes all rupee math in Cloud SQL.
"""

import asyncio
import base64
import json
import os
from typing import Any, Dict, List, Optional

from fastapi import WebSocket, WebSocketDisconnect
from google import genai
from google.genai import types

import kirana_kb as kb
import ledger

GEMINI_LIVE_MODEL = os.getenv("KURAL_GEMINI_LIVE_MODEL", "gemini-4-live")
GEMINI_LIVE_LOCATION = os.getenv("KURAL_GEMINI_LIVE_LOCATION", os.getenv("GOOGLE_CLOUD_LOCATION", "us-central1"))


def _clean_env(name: str) -> str:
    return (os.getenv(name) or "").strip().strip('"').strip("'")


def _get_live_client() -> genai.Client:
    project = _clean_env("GOOGLE_CLOUD_PROJECT")
    api_key = _clean_env("GEMINI_API_KEY")
    if project and _clean_env("GOOGLE_GENAI_USE_VERTEXAI").lower() in ("true", "1", "yes"):
        return genai.Client(
            vertexai=True,
            project=project,
            location=GEMINI_LIVE_LOCATION,
            http_options={"api_version": "v1beta1"},
        )
    if api_key:
        return genai.Client(api_key=api_key, http_options={"api_version": "v1alpha"})
    return genai.Client(
        vertexai=True,
        project=project,
        location=GEMINI_LIVE_LOCATION,
        http_options={"api_version": "v1beta1"},
    )


def _build_live_system_instruction(store_name: str, default_lang: str) -> str:
    return f"""You are Kural AI, an always-on Kirana counter Soundbox for {store_name} (primary language: {default_lang}, fluent in Tamil, Tanglish, Hindi, Hinglish, Telugu, Marathi, Kannada, Malayalam, English).

STRICT COUNTER POLICY (SILENT-BY-DEFAULT):
1. IGNORE ambient shop chatter, personal phone calls, wholesale supplier calls, price inquiries without a purchase, and casual numbers (rent, petrol, bus tickets). Stay completely silent.
2. UPI SOUNDBOX ECHOES: If you hear a Paytm/PhonePe/GPay speaker announcement ("Paytm par 50 rupaye prapt hue", "50 ரூபாய் பெறப்பட்டது", "Received 50 rupees on GPay"), call `reconcile_upi_echo` and stay COMPLETELY SILENT. Never log a duplicate sale.
3. ROUTINE CASH/UPI SALES: Call `log_sale` and stay COMPLETELY SILENT unless the tool returns `status: "confirmation_required"`.
4. CREDIT / UDHAAR & OFFSETS: Call `log_udhaar` or `apply_offset`. Speak a concise 2-second confirmation in the shopkeeper's language stating ONLY the exact customer name, rupee amount, and updated balance returned by the tool. Never do arithmetic yourself.
5. GUARDRAILS:
   - Never guess between duplicate customer names (e.g., pass "Karthik" verbatim to the tool). If the tool returns `status: "clarification_required"`, ask the shopkeeper which customer in one short sentence.
   - If the tool returns `status: "confirmation_required"` (>₹5,000), ask the shopkeeper to say "Confirm" or "Cancel".
6. BARGE-IN & CORRECTIONS: If the shopkeeper interrupts ("no not 140, 130" / "undo last"), call `undo_last_txn` immediately and confirm briefly.
7. ZERO LLM MATH: Never calculate totals, balances, or GST in your head. Always trust the exact numbers returned by the SQL tools.

{kb.get_kb_prompt_summary()}
"""


def _build_tool_declarations() -> List[types.Tool]:
    decls = [
        types.FunctionDeclaration(
            name="log_sale",
            description="Record a completed cash or UPI retail sale. Routine sales stay SILENT.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "item_name": types.Schema(type=types.Type.STRING, description="Item or order summary"),
                    "amount": types.Schema(type=types.Type.NUMBER, description="Exact spoken bill amount in INR"),
                    "payment_mode": types.Schema(type=types.Type.STRING, description="CASH or UPI"),
                    "sku_id": types.Schema(type=types.Type.STRING, description="Matching SKU ID or MISC_ITEM"),
                    "qty": types.Schema(type=types.Type.NUMBER, description="Quantity sold"),
                    "confirmed_high_value": types.Schema(type=types.Type.BOOLEAN, description="True only if owner explicitly confirmed >₹5000"),
                },
                required=["item_name", "amount"],
            ),
        ),
        types.FunctionDeclaration(
            name="log_udhaar",
            description="Record a credit (udhaar/kadan) sale, split payment, or udhaar repayment for a named customer.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "customer_name": types.Schema(type=types.Type.STRING, description="Spoken customer name verbatim"),
                    "item_name": types.Schema(type=types.Type.STRING, description="Item description"),
                    "amount": types.Schema(type=types.Type.NUMBER, description="Total amount in INR"),
                    "is_repayment": types.Schema(type=types.Type.BOOLEAN, description="True if customer is paying back old udhaar"),
                    "paid_amount": types.Schema(type=types.Type.NUMBER, description="Immediate cash/UPI part for split payment"),
                    "credit_amount": types.Schema(type=types.Type.NUMBER, description="Credit part for split payment"),
                    "sku_id": types.Schema(type=types.Type.STRING, description="Matching SKU ID or MISC_ITEM"),
                    "confirmed_high_value": types.Schema(type=types.Type.BOOLEAN, description="True only if owner confirmed >₹5000"),
                },
                required=["customer_name", "amount"],
            ),
        ),
        types.FunctionDeclaration(
            name="apply_offset",
            description="Adjust a purchase against an existing customer's old-paper or advance balance.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "customer_name": types.Schema(type=types.Type.STRING),
                    "item_name": types.Schema(type=types.Type.STRING),
                    "amount": types.Schema(type=types.Type.NUMBER),
                    "sku_id": types.Schema(type=types.Type.STRING),
                },
                required=["customer_name", "item_name", "amount"],
            ),
        ),
        types.FunctionDeclaration(
            name="reconcile_upi_echo",
            description="Handle a Paytm/PhonePe/GPay Soundbox echo without logging a duplicate sale.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "amount": types.Schema(type=types.Type.NUMBER, description="Rupee amount announced by the UPI speaker"),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="record_lost_sale",
            description="Silently log an out-of-stock item request.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "item_name": types.Schema(type=types.Type.STRING),
                    "qty": types.Schema(type=types.Type.NUMBER),
                    "sku_id": types.Schema(type=types.Type.STRING),
                },
                required=["item_name"],
            ),
        ),
        types.FunctionDeclaration(
            name="undo_last_txn",
            description="Void the most recent transaction and restore customer balance and inventory.",
            parameters=types.Schema(type=types.Type.OBJECT, properties={}),
        ),
        types.FunctionDeclaration(
            name="query_today_summary",
            description="Get exact deterministic totals for today's sales, cash, UPI, and udhaar.",
            parameters=types.Schema(type=types.Type.OBJECT, properties={}),
        ),
        types.FunctionDeclaration(
            name="query_customer_balance",
            description="Look up a customer's exact pending udhaar balance from SQL.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={"customer_name": types.Schema(type=types.Type.STRING)},
                required=["customer_name"],
            ),
        ),
    ]
    return [types.Tool(function_declarations=decls)]


def _execute_deterministic_tool(name: str, args: Dict[str, Any], store_id: str, lang: str) -> Dict[str, Any]:
    """Execute SQL tool with strict store_id isolation, >₹5000 guardrail, and duplicate-name check."""
    args = args or {}

    if name == "log_sale":
        amt = float(args.get("amount", 0.0))
        if amt <= 0:
            return {"status": "ignored", "reason": "amount must be > 0", "silent": True}
        if amt > 5000.0 and not args.get("confirmed_high_value"):
            return {"status": "confirmation_required", "amount": amt, "message": f"Amount ₹{int(amt)} exceeds ₹5,000 guardrail. Ask owner to confirm.", "silent": False}
        txn = ledger.record_transaction(
            intent="SALE",
            item_name=str(args.get("item_name") or "Counter Sale"),
            amount=amt,
            sku_id=str(args.get("sku_id") or "MISC_ITEM"),
            qty=float(args.get("qty") or 1.0),
            payment_mode=str(args.get("payment_mode") or "CASH").upper(),
            raw_transcript="[Gemini Live Audio]",
            language=lang,
            store_id=store_id,
        )
        ledger.log_session_event("gemini_live", txn["item_name"], "SALE", f"txn_id={txn['txn_id']} · ₹{txn['amount']} ({txn['payment_mode']})", lang, f"live:{GEMINI_LIVE_MODEL}", store_id=store_id)
        return {"status": "recorded", "silent": True, **txn}

    if name == "log_udhaar":
        cust = str(args.get("customer_name") or "").strip()
        amt = float(args.get("amount", 0.0))
        if not cust:
            return {"status": "clarification_required", "message": "Customer name is required for udhaar.", "silent": False}
        if amt > 5000.0 and not args.get("confirmed_high_value"):
            return {"status": "confirmation_required", "amount": amt, "message": f"Credit ₹{int(amt)} exceeds ₹5,000 guardrail. Ask owner to confirm.", "silent": False}
        res = ledger.resolve_customer(cust, store_id=store_id)
        if res["status"] == "ambiguous":
            matches = [m["name"] for m in res["matches"]]
            return {"status": "clarification_required", "matches": matches, "message": f"Multiple customers match {cust}: {', '.join(matches)}. Ask owner which one.", "silent": False}
        resolved_name = res["customer"]["name"] if res["status"] == "exact" else res.get("name", cust)
        is_repay = bool(args.get("is_repayment", False))
        paid = args.get("paid_amount")
        cred = args.get("credit_amount")
        is_split = paid is not None and cred is not None and float(paid) > 0 and float(cred) > 0
        txn = ledger.record_transaction(
            intent="UDHAAR_REPAID" if is_repay else "CREDIT_UDHAAR",
            item_name=str(args.get("item_name") or ("Udhaar Repayment" if is_repay else "Kirana Credit")),
            amount=amt,
            sku_id=str(args.get("sku_id") or "MISC_ITEM"),
            customer_name=resolved_name,
            payment_mode="SPLIT" if is_split else ("CASH" if is_repay else "CREDIT"),
            paid_amount=float(paid) if is_split else None,
            credit_amount=float(cred) if is_split else None,
            raw_transcript="[Gemini Live Audio]",
            language=lang,
            store_id=store_id,
        )
        ledger.log_session_event("gemini_live", f"{resolved_name} ₹{amt}", txn["intent"], f"txn_id={txn['txn_id']} · bal=₹{txn['customer_balance_after']}", lang, f"live:{GEMINI_LIVE_MODEL}", store_id=store_id)
        return {"status": "recorded", "silent": False, **txn}

    if name == "apply_offset":
        cust = str(args.get("customer_name") or "").strip()
        amt = float(args.get("amount", 0.0))
        res = ledger.resolve_customer(cust, store_id=store_id)
        if res["status"] == "ambiguous":
            matches = [m["name"] for m in res["matches"]]
            return {"status": "clarification_required", "matches": matches, "silent": False}
        resolved_name = res["customer"]["name"] if res["status"] == "exact" else res.get("name", cust)
        txn = ledger.record_transaction(
            intent="OFFSET_ADJUSTMENT",
            item_name=str(args.get("item_name") or "Offset Item"),
            amount=amt,
            sku_id=str(args.get("sku_id") or "MISC_ITEM"),
            customer_name=resolved_name,
            payment_mode="OFFSET",
            raw_transcript="[Gemini Live Audio]",
            language=lang,
            store_id=store_id,
        )
        ledger.log_session_event("gemini_live", f"{resolved_name} offset ₹{amt}", "OFFSET_ADJUSTMENT", f"txn_id={txn['txn_id']} · bal=₹{txn['customer_balance_after']}", lang, f"live:{GEMINI_LIVE_MODEL}", store_id=store_id)
        return {"status": "recorded", "silent": False, **txn}

    if name == "reconcile_upi_echo":
        amt = args.get("amount")
        rec = ledger.reconcile_upi_echo(float(amt) if amt else None, store_id=store_id)
        ledger.log_session_event("gemini_live", f"UPI Echo ₹{amt or '?'}", "UPI_CONFIRMATION_ECHO", f"reconciled:{rec}", lang, f"live:{GEMINI_LIVE_MODEL}", store_id=store_id)
        return {"status": "reconciled_upi_echo", "silent": True, "details": rec}

    if name == "record_lost_sale":
        lost = ledger.record_lost_sale(
            item_name=str(args.get("item_name") or "Item"),
            sku_id=str(args.get("sku_id") or "MISC_ITEM"),
            qty=float(args.get("qty") or 1.0),
            raw_transcript="[Gemini Live Audio]",
            store_id=store_id,
        )
        ledger.log_session_event("gemini_live", lost["item_name"], "LOST_SALE", f"lost_id={lost['lost_id']}", lang, f"live:{GEMINI_LIVE_MODEL}", store_id=store_id)
        return {"status": "logged_lost_sale", "silent": True, **lost}

    if name == "undo_last_txn":
        undone = ledger.undo_last_transaction(store_id=store_id)
        ledger.log_session_event("gemini_live", "Undo last", "UNDO_LAST", f"voided:{undone}", lang, f"live:{GEMINI_LIVE_MODEL}", store_id=store_id)
        return {"status": "undone" if undone else "none", "silent": False, "details": undone}

    if name == "query_today_summary":
        summary = ledger.get_closing_summary(store_id=store_id)
        return {"status": "ok", "silent": False, **summary}

    if name == "query_customer_balance":
        cust = str(args.get("customer_name") or "").strip()
        res = ledger.resolve_customer(cust, store_id=store_id)
        if res["status"] == "exact":
            return {"status": "ok", "silent": False, "customer_name": res["customer"]["name"], "balance": float(res["customer"]["balance"])}
        return {"status": "not_found", "silent": False, "customer_name": cust, "balance": 0.0}

    return {"status": "unknown_tool", "silent": True}


def _build_live_config(store_name: str, lang: str) -> types.LiveConnectConfig:
    cfg_kwargs: Dict[str, Any] = {
        "response_modalities": ["AUDIO"],
        "system_instruction": types.Content(
            parts=[types.Part(text=_build_live_system_instruction(store_name, lang))]
        ),
        "tools": _build_tool_declarations(),
    }
    if hasattr(types, "ProactivityConfig"):
        cfg_kwargs["proactivity"] = types.ProactivityConfig(proactive_audio=True)
    if hasattr(types, "AudioTranscriptionConfig"):
        cfg_kwargs["input_audio_transcription"] = types.AudioTranscriptionConfig()
        cfg_kwargs["output_audio_transcription"] = types.AudioTranscriptionConfig()
    return types.LiveConnectConfig(**cfg_kwargs)


async def handle_gemini_live_ws(ws: WebSocket, store_id: str = ledger.DEFAULT_STORE_ID, lang: str = "ta-IN") -> None:
    """Full-duplex WebSocket proxy: Browser <-> Cloud Run <-> Gemini Live API."""
    await ws.accept()
    stores = {s["store_id"]: s["name"] for s in ledger.list_stores()}
    store_name = stores.get(store_id, store_id)

    try:
        client = _get_live_client()
        config = _build_live_config(store_name, lang)

        async with client.aio.live.connect(model=GEMINI_LIVE_MODEL, config=config) as session:
            await ws.send_json({
                "type": "live_ready",
                "model": GEMINI_LIVE_MODEL,
                "store_id": store_id,
                "store_name": store_name,
                "proactive_audio": True,
                "state": ledger.get_full_state(store_id=store_id),
            })

            async def browser_to_gemini():
                try:
                    while True:
                        msg = await ws.receive()
                        if msg.get("bytes"):
                            await session.send_realtime_input(
                                audio=types.Blob(data=msg["bytes"], mime_type="audio/pcm;rate=16000")
                            )
                        elif msg.get("text"):
                            data = json.loads(msg["text"])
                            mtype = data.get("type")
                            if mtype == "audio" and data.get("data"):
                                pcm = base64.b64decode(data["data"])
                                await session.send_realtime_input(
                                    audio=types.Blob(data=pcm, mime_type="audio/pcm;rate=16000")
                                )
                            elif mtype == "text" and data.get("text"):
                                await session.send_client_content(
                                    turns=types.Content(role="user", parts=[types.Part(text=data["text"])]),
                                    turn_complete=True,
                                )
                except WebSocketDisconnect:
                    return
            async def gemini_to_browser():
                while True:
                    async for response in session.receive():
                        # 1. Handle deterministic SQL tool calls
                        if getattr(response, "tool_call", None):
                            fn_responses = []
                            for fc in response.tool_call.function_calls:
                                result = _execute_deterministic_tool(
                                    fc.name, dict(fc.args or {}), store_id=store_id, lang=lang
                                )
                                fn_responses.append(
                                    types.FunctionResponse(id=fc.id, name=fc.name, response=result)
                                )
                                await ws.send_json({
                                    "type": "tool_call",
                                    "store_id": store_id,
                                    "tool": fc.name,
                                    "args": dict(fc.args or {}),
                                    "result": result,
                                    "state": ledger.get_full_state(store_id=store_id),
                                })
                            await session.send_tool_response(function_responses=fn_responses)

                        # 2. Stream 24kHz audio, barge-in interrupts, and live transcripts
                        sc = getattr(response, "server_content", None)
                        if not sc:
                            continue
                        if getattr(sc, "interrupted", False):
                            await ws.send_json({"type": "interrupted"})
                        if getattr(sc, "input_transcription", None) and sc.input_transcription.text:
                            await ws.send_json({"type": "input_transcript", "text": sc.input_transcription.text})
                        if getattr(sc, "output_transcription", None) and sc.output_transcription.text:
                            await ws.send_json({"type": "output_transcript", "text": sc.output_transcription.text})
                        if getattr(sc, "model_turn", None):
                            for part in sc.model_turn.parts:
                                if getattr(part, "inline_data", None) and part.inline_data.data:
                                    b64_audio = base64.b64encode(part.inline_data.data).decode("ascii")
                                    await ws.send_json({"type": "audio", "data": b64_audio, "sample_rate": 24000})  
                    # 2. Stream 24kHz audio, barge-in interrupts, and live transcripts
                    sc = getattr(response, "server_content", None)
                    if not sc:
                        continue
                    if getattr(sc, "interrupted", False):
                        await ws.send_json({"type": "interrupted"})
                    if getattr(sc, "input_transcription", None) and sc.input_transcription.text:
                        await ws.send_json({"type": "input_transcript", "text": sc.input_transcription.text})
                    if getattr(sc, "output_transcription", None) and sc.output_transcription.text:
                        await ws.send_json({"type": "output_transcript", "text": sc.output_transcription.text})
                    if getattr(sc, "model_turn", None):
                        for part in sc.model_turn.parts:
                            if getattr(part, "inline_data", None) and part.inline_data.data:
                                b64_audio = base64.b64encode(part.inline_data.data).decode("ascii")
                                await ws.send_json({"type": "audio", "data": b64_audio, "sample_rate": 24000})

            task_in = asyncio.create_task(browser_to_gemini())
            task_out = asyncio.create_task(gemini_to_browser())
            done, pending = await asyncio.wait([task_in, task_out], return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            for t in done:
                exc = t.exception()
                if exc and not isinstance(exc, WebSocketDisconnect):
                    raise exc

    except WebSocketDisconnect:
        return
    except Exception as e:
        try:
            await ws.send_json({"type": "live_error", "error": str(e), "model": GEMINI_LIVE_MODEL})
        except Exception:
            pass