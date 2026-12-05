"""
Kural AI — FastAPI + WebSocket Orchestrator (v2.0 — Multi-Store Cloud SQL + Pilot Telemetry)
Handles live audio/text, per-store 120s rolling context, ORDER_LISTING buffering,
in-place PAYMENT_MODE_UPDATE, unanchored MISC_ITEM casual-number guardrail,
₹0 ghost-sale protection, 5s soundbox dedupe, pending confirmations, and GSTR-1 export.
"""

import os
import re
import time
from datetime import datetime, timezone as _kural_tz, timedelta as _kural_td
from typing import Dict, List, Optional

from fastapi import FastAPI, File, Form, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import kirana_kb as kb
import ledger
import voice_pipeline as vp
import whatsapp_builder as wb
import gemini_live
_IST = _kural_tz(_kural_td(hours=5, minutes=30))

app = FastAPI(title="Kural AI — Kirana Soundbox + WhatsApp Assistant", version="2.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

os.makedirs("static", exist_ok=True)
app.mount("/static", StaticFiles(directory="static"), name="static")

# Module-level state for the default store (keeps smoke_test.py 100% compatible)
RECENT_CONTEXT: List[Dict] = []
WHATSAPP_FEED: List[Dict] = []
PENDING_CONFIRMATION: Optional[Dict] = None
LAST_COMMITTED_TXN: Optional[Dict] = None
LAST_SOUNDBOX_CLIP: Dict = {"text": "", "epoch": 0.0}

# Isolated per-store runtime state so concurrent stores never bleed into each other
STORE_RUNTIME: Dict[str, Dict] = {
    ledger.DEFAULT_STORE_ID: {
        "recent_context": RECENT_CONTEXT,
        "whatsapp_feed": WHATSAPP_FEED,
        "pending_confirmation": None,
        "last_committed_txn": None,
        "last_soundbox_clip": LAST_SOUNDBOX_CLIP,
    }
}


def _get_store_runtime(store_id: str = ledger.DEFAULT_STORE_ID) -> Dict:
    sid = (store_id or ledger.DEFAULT_STORE_ID).strip() or ledger.DEFAULT_STORE_ID
    if sid not in STORE_RUNTIME:
        STORE_RUNTIME[sid] = {
            "recent_context": [],
            "whatsapp_feed": [],
            "pending_confirmation": None,
            "last_committed_txn": None,
            "last_soundbox_clip": {"text": "", "epoch": 0.0},
        }
    return STORE_RUNTIME[sid]


def _get_pending(sid: str) -> Optional[Dict]:
    if sid == ledger.DEFAULT_STORE_ID:
        return PENDING_CONFIRMATION
    return _get_store_runtime(sid)["pending_confirmation"]


def _set_pending(sid: str, value: Optional[Dict]) -> None:
    global PENDING_CONFIRMATION
    if sid == ledger.DEFAULT_STORE_ID:
        PENDING_CONFIRMATION = value
    _get_store_runtime(sid)["pending_confirmation"] = value


def _get_last_txn(sid: str) -> Optional[Dict]:
    if sid == ledger.DEFAULT_STORE_ID:
        return LAST_COMMITTED_TXN
    return _get_store_runtime(sid)["last_committed_txn"]


def _set_last_txn(sid: str, value: Optional[Dict]) -> None:
    global LAST_COMMITTED_TXN
    if sid == ledger.DEFAULT_STORE_ID:
        LAST_COMMITTED_TXN = value
    _get_store_runtime(sid)["last_committed_txn"] = value


class ConnectionManager:
    def __init__(self):
        self.active: List[WebSocket] = []

    async def connect(self, ws: WebSocket):
        await ws.accept()
        self.active.append(ws)

    def disconnect(self, ws: WebSocket):
        if ws in self.active:
            self.active.remove(ws)

    async def broadcast(self, payload: Dict):
        dead = []
        for ws in self.active:
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws)


manager = ConnectionManager()


class TextUtteranceRequest(BaseModel):
    transcript: str
    lang: str = "ta-IN"
    wake_word_only: bool = False
    quiet_mode: bool = False
    source: str = "soundbox"
    weather: str = "Normal"
    bypass_wake_word: bool = False
    tts_enabled: bool = True
    store_id: str = ledger.DEFAULT_STORE_ID


@app.on_event("startup")
def on_startup():
    try:
        ledger.init_db(force_reseed=False)
    except Exception as e:
        print(f"[Kural Startup Warning] init_db error: {e}")


def _prune_context(rt: Dict) -> List[Dict]:
    now_ts = time.time()
    rt["recent_context"][:] = [
        c for c in rt["recent_context"] if (now_ts - c.get("epoch", 0)) <= 120.0
    ][-6:]
    return rt["recent_context"]


def _clear_buffered_orders(rt: Dict) -> None:
    """Remove already-billed ORDER_LISTING turns so follow-up clips never re-bill them."""
    rt["recent_context"][:] = [
        c for c in rt["recent_context"] if c.get("intent") != "ORDER_LISTING"
    ]


def _is_payment_mode_only_followup(sid: str, cleaned_in: str, intent: str, payment_mode: str) -> bool:
    last_txn = _get_last_txn(sid)
    if not last_txn or (time.time() - last_txn.get("epoch", 0.0)) > 120.0:
        return False
    lowered_all = cleaned_in.lower()
    has_both_modes = (
        any(w in lowered_all for w in ["cash", "नकद", "कैश", "ரொக்கம்"])
        and any(w in lowered_all for w in ["gpay", "google pay", "upi", "paytm", "phonepe", "online", "qr"])
    )
    if has_both_modes and vp._extract_amounts(cleaned_in):
        return False
    has_credit_cue = any(
        w in lowered_all for w in [
            "credit", "udhaar", "udhar", "kadan", "கடன்", "उधार",
            "account", "கணக்கு", "khata", "அப்புறம் தரேன்", "அப்புறமா தரேன்", "baad mein",
        ]
    )
    if intent in ("PAYMENT_MODE_UPDATE", "AMEND_LAST", "CREDIT_UDHAAR", "SALE") and has_credit_cue and not vp._extract_amounts(cleaned_in):
        return True
    if intent == "PAYMENT_MODE_UPDATE":
        return True
    if intent != "SALE":
        return False

    lowered = cleaned_in.lower()
    has_digits = bool(vp._extract_amounts(cleaned_in))
    has_amount_words = any(
        w in lowered for w in ["₹", "rupee", "rupay", "roobai", "ரூபாய்", "total", "motham", "மொத்தம்", "कुल"]
    )
    has_payment_cue = any(
        w in lowered for w in ["gpay", "google pay", "upi", "paytm", "phonepe", "online", "qr", "cash", "ரொக்கம்"]
    )
    has_new_sku = kb.find_sku(lowered) is not None

    return (not has_digits) and (not has_amount_words) and (not has_new_sku) and (
        has_payment_cue or payment_mode in ("UPI", "CASH")
    )


def _is_unanchored_misc_sale(
    cleaned_in: str,
    intent: str,
    sku_id: str,
    item_name: str,
    amount: float,
    ctx: List[Dict],
) -> bool:
    if intent != "SALE":
        return False

    generic_names = {"", "general kirana item", "misc", "misc item", "miscellaneous", "item", "kirana item"}
    is_generic_misc = (sku_id == "MISC_ITEM") and ((item_name or "").strip().lower() in generic_names)
    if not is_generic_misc:
        return False

    has_pending_order = any(c.get("intent") == "ORDER_LISTING" for c in ctx)
    if has_pending_order:
        return False

    lowered = cleaned_in.lower()
    has_explicit_bill_cue = any(
        w in lowered for w in ["total", "motham", "மொத்தம்", "bill", "பில்", "कुल", "aachu", "ஆச்சு"]
    )
    if not has_explicit_bill_cue:
        return True

    if amount > 1000.0:
        return True

    return False


def _append_whatsapp(rt: Dict, msg: Dict, tts_enabled: bool = True) -> Dict:
    if msg.get("generate_voice_note") and tts_enabled:
        b64 = vp.synthesize_speech_b64(msg.get("voice_note_script", ""), msg.get("language", "ta-IN"))
        if b64:
            msg["audio_b64"] = b64
    feed = rt["whatsapp_feed"]
    msg["id"] = f"wa_{int(time.time() * 1000)}_{len(feed)}"
    feed.append(msg)
    if len(feed) > 80:
        feed[:] = feed[-80:]
    return msg


def _try_resolve_pending(
    rt: Dict,
    transcript: str,
    lang: str,
    quiet_mode: bool,
    source: str,
    tts_enabled: bool,
    store_id: str,
) -> Optional[Dict]:
    """Complete or cancel a paused duplicate-name or high-value entry within 60s."""
    pending = _get_pending(store_id)
    if not pending:
        return None
    if time.time() - pending.get("epoch", 0) > 60.0:
        _set_pending(store_id, None)
        return None

    lowered = transcript.lower()
    ptype = pending["type"]
    ev = pending["event"]
    p_lang = pending.get("lang") or lang

    if any(w in lowered for w in ["cancel", "vendam", "வேண்டாம்", "nahi", "नहीं", "skip", "leave it"]):
        _set_pending(store_id, None)
        reply = vp.build_soundbox_reply("CANCELLED_PENDING", {}, p_lang, quiet_mode)
        reply_en = vp.build_soundbox_english("CANCELLED_PENDING", {}, quiet_mode)
        ledger.log_session_event(
            source, transcript, "CANCELLED_PENDING", "pending_cancelled",
            p_lang, "pending-resolved", "Cancelled pending entry.", store_id=store_id,
        )
        audio_b64 = vp.synthesize_speech_b64(reply, p_lang) if (reply and tts_enabled) else None
        return {
            "store_id": store_id, "transcript": transcript, "language": p_lang, "provider": "pending-resolved",
            "results": [{"intent": "CANCELLED_PENDING", "status": "cancelled"}],
            "soundbox_text": reply, "soundbox_english": reply_en, "soundbox_audio_b64": audio_b64,
            "new_whatsapp_messages": [], "state": ledger.get_full_state(store_id=store_id),
        }

    if ptype == "AMBIGUOUS_CUSTOMER":
        chosen = None
        for m in pending.get("matches", []):
            ml = m.lower()
            is_auto = ("auto" in lowered or "ஆட்டோ" in lowered or "ऑटो" in lowered) and "auto" in ml
            is_2nd = ("2nd" in lowered or "second" in lowered or "street" in lowered or "ரெண்டாவது" in lowered or "दूसरी" in lowered) and "2nd" in ml
            if ml in lowered or is_auto or is_2nd:
                chosen = m
                break
        if not chosen:
            _set_pending(store_id, None)
            return None
        ev["customer_name"] = chosen
        _set_pending(store_id, None)
    elif ptype == "HIGH_VALUE_CONFIRM":
        if any(w in lowered for w in ["yes", "confirm", "ok", "seri", "சரி", "aama", "ஆமா", "haan", "हाँ", "ha"]):
            _set_pending(store_id, None)
        else:
            _set_pending(store_id, None)
            return None
    elif ptype == "MISSING_CREDIT_CUSTOMER":
        cleaned_name = transcript
        for noise in [
            "name", "per", "peru", "பெயர்", "பேர்", "naam", "नाम", "account", "khata", "khate",
            "கணக்கில்", "கணக்குல", "வச்சுக்கோங்க", "வச்சுக்கோ", "போடுங்க", "சேருங்க",
            "खाते", "में", "लिख", "दो", "add", "to", "credit", "udhaar", "udhar", "கடன்",
        ]:
            cleaned_name = re.sub(rf"(?i)\b{re.escape(noise)}\b", " ", cleaned_name)
        cleaned_name = re.sub(r"[.,!?;:₹\d]+", " ", cleaned_name).strip()
        cleaned_name = " ".join(cleaned_name.split()[:3])
        if not cleaned_name:
            _set_pending(store_id, None)
            return None
        ev["customer_name"] = cleaned_name.title() if cleaned_name.isascii() else cleaned_name
        old_id = pending.get("old_txn_id")
        if old_id:
            ledger.void_transaction_by_id(old_id, store_id=store_id)
        _set_pending(store_id, None)

    txn = ledger.record_transaction(
        intent=ev["intent"], item_name=ev["item_name"], amount=ev["amount"],
        sku_id=ev["sku_id"], qty=ev["qty"], customer_name=ev.get("customer_name", ""),
        payment_mode=ev.get("payment_mode", "CASH"),
        paid_amount=ev.get("paid_amount"), credit_amount=ev.get("credit_amount"),
        raw_transcript=f"{ev.get('raw_transcript', '')} [Confirmed: {transcript}]",
        language=p_lang, weather=ev.get("weather", "Normal"), store_id=store_id,
    )
    _clear_buffered_orders(rt)
    _set_last_txn(store_id, {
        "txn_id": txn["txn_id"], "item_name": txn["item_name"],
        "amount": txn["amount"], "payment_mode": txn["payment_mode"], "epoch": time.time(),
    })

    reply = vp.build_soundbox_reply(ev["intent"], txn, p_lang, quiet_mode)
    reply_en = vp.build_soundbox_english(ev["intent"], txn, quiet_mode)
    new_wa = []
    if ev["intent"] in ("CREDIT_UDHAAR", "OFFSET_ADJUSTMENT", "UDHAAR_REPAID"):
        new_wa.append(_append_whatsapp(rt, wb.build_owner_txn_alert(txn, p_lang), tts_enabled))
        if txn.get("customer_name") and ev["intent"] in ("CREDIT_UDHAAR", "UDHAAR_REPAID"):
            new_wa.append(_append_whatsapp(rt, wb.build_customer_receipt(txn, p_lang), tts_enabled))

    ledger.log_session_event(
        source, transcript, ev["intent"],
        f"confirmed_txn_id={txn['txn_id']} · {txn['customer_name']} · ₹{txn['amount']}",
        p_lang, "pending-resolved", f"Confirmed {txn['customer_name']} ₹{int(txn['amount'])}.",
        store_id=store_id,
    )
    audio_b64 = vp.synthesize_speech_b64(reply, p_lang) if (reply and tts_enabled) else None
    return {
        "store_id": store_id, "transcript": transcript, "language": p_lang, "provider": "pending-resolved",
        "results": [{"intent": ev["intent"], "status": "recorded_after_confirm", "details": txn}],
        "soundbox_text": reply, "soundbox_english": reply_en, "soundbox_audio_b64": audio_b64,
        "new_whatsapp_messages": new_wa, "state": ledger.get_full_state(store_id=store_id),
    }


def process_transcript(
    transcript: str,
    lang: str = "ta-IN",
    wake_word_only: bool = False,
    quiet_mode: bool = False,
    source: str = "soundbox",
    weather: str = "Normal",
    bypass_wake_word: bool = False,
    tts_enabled: bool = True,
    store_id: str = ledger.DEFAULT_STORE_ID,
) -> Dict:
    sid = (store_id or ledger.DEFAULT_STORE_ID).strip() or ledger.DEFAULT_STORE_ID
    rt = _get_store_runtime(sid)
    cleaned_in = (transcript or "").strip()

    # 5-second identical-clip deduplicator for live hands-free mic only
    if source == "soundbox" and cleaned_in:
        now_t = time.time()
        last_clip = rt["last_soundbox_clip"]
        if cleaned_in.lower() == last_clip["text"] and (now_t - last_clip["epoch"]) < 5.0:
            return {
                "store_id": sid, "transcript": cleaned_in, "language": lang, "provider": "dedupe-guard",
                "results": [{"intent": "CHATTER", "status": "duplicate_clip_ignored"}],
                "soundbox_text": "", "soundbox_english": "", "soundbox_audio_b64": None,
                "new_whatsapp_messages": [], "state": ledger.get_full_state(store_id=sid),
            }
        last_clip["text"] = cleaned_in.lower()
        last_clip["epoch"] = now_t

    resolved = _try_resolve_pending(rt, cleaned_in, lang, quiet_mode, source, tts_enabled, store_id=sid)
    if resolved:
        return resolved

    ctx = _prune_context(rt)
    skip_wake = bypass_wake_word or (source in ("whatsapp_reply", "wispr_dictate"))

    parsed = vp.parse_utterance(
        transcript=cleaned_in,
        recent_context=ctx,
        default_lang=lang,
        wake_word_only=wake_word_only,
        bypass_wake_word=skip_wake,
    )
    detected_lang = (
        lang
        if (("mic" in (source or "").lower() or "audio" in (source or "").lower()) and lang in vp.SUPPORTED_LANGS)
        else (parsed.get("language") or lang)
    )
    en_transcript = (parsed.get("english_transcript") or "").strip()
    provider = parsed.get("provider", "offline")
    events = parsed.get("events") or [{"intent": "CHATTER"}]

    results: List[Dict] = []
    new_wa_messages: List[Dict] = []
    soundbox_texts: List[str] = []
    soundbox_en_texts: List[str] = []

    for ev in events:
        intent = (ev.get("intent") or "CHATTER").upper()
        sku_id = ev.get("sku_id") or "MISC_ITEM"
        item_name = ev.get("item_name") or kb.get_sku_by_id(sku_id)["name"]
        qty = float(ev.get("qty") or 1.0)
        amount = float(ev.get("amount") or 0.0)
        cust_raw = (ev.get("customer_name") or "").strip()
        payment_mode = (ev.get("payment_mode") or "CASH").upper()

        # 0a. In-place payment mode follow-up
        if _is_payment_mode_only_followup(sid, cleaned_in, intent, payment_mode):
            low_in = cleaned_in.lower()
            is_credit_switch = (
                payment_mode in ("CREDIT", "UDHAAR")
                or any(w in low_in for w in ["credit", "udhaar", "udhar", "kadan", "கடன்", "उधार", "account", "கணக்கு", "khata", "அப்புறம் தரேன்", "அப்புறமா தரேன்", "baad mein"])
            )
            last_txn = _get_last_txn(sid)
            if is_credit_switch:
                prev_txn_id = last_txn["txn_id"]
                prev_item = last_txn.get("item_name") or item_name
                prev_amt = float(last_txn.get("amount") or amount or 0.0)
                if cust_raw:
                    ledger.void_transaction_by_id(prev_txn_id, store_id=sid)
                    intent = "CREDIT_UDHAAR"
                    item_name = prev_item
                    sku_id = "MISC_ITEM"
                    qty = 1.0
                    amount = prev_amt
                    payment_mode = "CREDIT"
                else:
                    _set_pending(sid, {
                        "type": "MISSING_CREDIT_CUSTOMER", "epoch": time.time(), "lang": detected_lang,
                        "old_txn_id": prev_txn_id,
                        "event": {
                            "intent": "CREDIT_UDHAAR", "item_name": prev_item, "sku_id": "MISC_ITEM", "qty": 1.0,
                            "amount": prev_amt, "customer_name": "", "payment_mode": "CREDIT",
                            "paid_amount": None, "credit_amount": prev_amt,
                            "raw_transcript": cleaned_in, "weather": weather,
                        },
                    })
                    amt_i = int(prev_amt) if prev_amt.is_integer() else prev_amt
                    if detected_lang == "hi-IN":
                        ask = f"{amt_i} रुपये उधार किसके खाते में लिखना है?"
                    elif detected_lang == "ta-IN":
                        ask = f"{amt_i} ரூபாய் கடன் யார் கணக்கில் சேர்க்க வேண்டும்?"
                    else:
                        ask = f"Whose account should I add ₹{amt_i} credit to?"
                    soundbox_texts.append(ask)
                    soundbox_en_texts.append(f"Whose account should I add ₹{amt_i} credit to?")
                    ledger.log_session_event(
                        source, cleaned_in, "MISSING_CREDIT_CUSTOMER",
                        f"paused_credit_conversion: txn_id={prev_txn_id} · ₹{amt_i} (waiting for customer name)",
                        detected_lang, provider, en_transcript, store_id=sid,
                    )
                    results.append({"intent": "MISSING_CREDIT_CUSTOMER", "status": "customer_name_required", "amount": prev_amt})
                    continue
            else:
                target_mode = payment_mode
                if any(w in low_in for w in ["gpay", "google pay", "upi", "paytm", "phonepe", "online", "qr"]):
                    target_mode = "UPI"
                elif any(w in low_in for w in ["cash", "ரொக்கம்"]):
                    target_mode = "CASH"
                updated = ledger.update_transaction_payment_mode(last_txn["txn_id"], target_mode, store_id=sid)
                if updated:
                    last_txn["payment_mode"] = updated["payment_mode"]
                    last_txn["epoch"] = time.time()
                    ledger.log_session_event(
                        source, cleaned_in, "PAYMENT_MODE_UPDATE",
                        f"txn_id={updated['txn_id']} · {updated['item_name']} · ₹{updated['amount']} ({updated['old_mode']} → {updated['payment_mode']})",
                        detected_lang, provider, en_transcript, store_id=sid,
                    )
                    results.append({"intent": "PAYMENT_MODE_UPDATE", "status": "updated_payment_mode", "details": updated})
                    continue

        if intent == "PAYMENT_MODE_UPDATE":
            ledger.log_session_event(
                source, cleaned_in, "PAYMENT_MODE_UPDATE",
                "ignored (no recent transaction within 120s)",
                detected_lang, provider, en_transcript, store_id=sid,
            )
            results.append({"intent": "PAYMENT_MODE_UPDATE", "status": "ignored_no_recent_txn"})
            continue

        # 0b. Buffer unpriced item lists
        if intent == "ORDER_LISTING" or (intent in ("SALE", "CREDIT_UDHAAR", "OFFSET_ADJUSTMENT") and amount <= 0):
            if len(cleaned_in.split()) <= 1 and not vp._extract_amounts(cleaned_in) and not sku_id:
                ledger.log_session_event(source, cleaned_in, "CHATTER", "ignored_1word_noise", detected_lang, provider, en_transcript, store_id=sid)
                results.append({"intent": "CHATTER", "status": "ignored_1word_noise"})
                continue
            rt["recent_context"].append({
                "epoch": time.time(), "ts": datetime.now(_IST).strftime("%H:%M:%S"),
                "transcript": cleaned_in, "intent": "ORDER_LISTING", "txn_id": None, "amount": 0.0,
            })
            ledger.log_session_event(
                source, cleaned_in, "ORDER_LISTING", "buffered (waiting for bill total)",
                detected_lang, provider, en_transcript, store_id=sid,
            )
            results.append({"intent": "ORDER_LISTING", "status": "buffered_waiting_total"})
            break

        # 0c. Deterministic Guardrail: reject unanchored casual numbers dumped into MISC_ITEM
        if _is_unanchored_misc_sale(cleaned_in, intent, sku_id, item_name, amount, ctx):
            ledger.log_session_event(
                source, cleaned_in, "CHATTER",
                f"blocked_unanchored_misc (₹{amount} ignored — no item/order anchor)",
                detected_lang, provider, en_transcript, store_id=sid,
            )
            results.append({"intent": "CHATTER", "status": "blocked_unanchored_misc"})
            continue

        # 1. Silent Chatter / Price Inquiry / Wholesale Phone Call
        if intent in ("CHATTER", "PRICE_INQUIRY", "SUPPLIER_PHONE_CALL"):
            ledger.log_session_event(source, cleaned_in, intent, "silently_ignored", detected_lang, provider, en_transcript, store_id=sid)
            results.append({"intent": intent, "status": "ignored_silent"})
            continue

        # 2. Multilingual UPI Soundbox Echo
        if intent == "UPI_CONFIRMATION_ECHO":
            rec = ledger.reconcile_upi_echo(amount if amount > 0 else None, store_id=sid)
            if not rec and amount > 0:
                pending_orders = [c for c in ctx if c.get("intent") == "ORDER_LISTING"]
                if pending_orders:
                    order_label = pending_orders[-1].get("transcript", "Counter Order")[:60]
                    sale = ledger.log_sale(
                        item_name=order_label, sku_id="MISC_ITEM", qty=1,
                        amount=amount, payment_mode="UPI", raw_transcript=cleaned_in, store_id=sid,
                    )
                    _clear_buffered_orders(rt)
                    _set_last_txn(sid, {
                        "txn_id": sale["txn_id"], "item_name": sale["item_name"],
                        "amount": amount, "payment_mode": "UPI", "epoch": time.time(),
                    })
                    ledger.log_session_event(
                        source, cleaned_in, "SALE",
                        f"confirmed_by_upi_echo: txn_id={sale['txn_id']} · ₹{amount} (UPI)",
                        detected_lang, provider, en_transcript, store_id=sid,
                    )
                    results.append({"intent": "SALE", "status": "confirmed_by_upi_echo", "details": sale})
                    continue
            ledger.log_session_event(source, cleaned_in, intent, f"reconciled:{rec}", detected_lang, provider, en_transcript, store_id=sid)
            results.append({"intent": intent, "status": "reconciled_silent", "details": rec})
            continue

        # 3. Silent Lost Sale (Stockout)
        if intent == "LOST_SALE":
            lost = ledger.record_lost_sale(
                item_name=item_name, sku_id=sku_id, qty=qty,
                est_lost_revenue=amount if amount > 0 else None,
                reason="STOCKOUT", raw_transcript=cleaned_in, store_id=sid,
            )
            ledger.log_session_event(
                source, cleaned_in, intent, f"lost_sale_id={lost['lost_id']} · {lost['item_name']} (~₹{lost['est_lost_revenue']})",
                detected_lang, provider, en_transcript, store_id=sid,
            )
            results.append({"intent": intent, "status": "logged_silent", "details": lost})
            continue

        # 4. Brand Substitution
        if intent == "BRAND_SUBSTITUTION":
            txn = ledger.record_transaction(
                intent="BRAND_SUBSTITUTION", item_name=item_name, amount=amount,
                sku_id=sku_id, qty=qty, customer_name=cust_raw, payment_mode=payment_mode,
                raw_transcript=cleaned_in, language=detected_lang, weather=weather, store_id=sid,
            )
            _clear_buffered_orders(rt)
            _set_last_txn(sid, {
                "txn_id": txn["txn_id"], "item_name": txn["item_name"],
                "amount": txn["amount"], "payment_mode": txn["payment_mode"], "epoch": time.time(),
            })
            missing_id = ev.get("missing_sku_id") or "MILK_AAVIN_GRN"
            missing_sku = kb.get_sku_by_id(missing_id)
            lost = ledger.record_lost_sale(
                item_name=missing_sku["name"], sku_id=missing_sku["sku_id"],
                qty=qty, est_lost_revenue=0.0, reason="SUBSTITUTED", raw_transcript=cleaned_in, store_id=sid,
            )
            ledger.log_session_event(
                source, cleaned_in, intent, f"txn={txn['txn_id']} · ₹{txn['amount']} (sub for {missing_id})",
                detected_lang, provider, en_transcript, store_id=sid,
            )
            results.append({"intent": intent, "status": "logged_silent", "details": txn, "stockout_flag": lost})
            rt["recent_context"].append({
                "epoch": time.time(), "ts": datetime.now(_IST).strftime("%H:%M:%S"),
                "transcript": cleaned_in, "intent": intent, "txn_id": txn["txn_id"],
                "amount": amount, "item_name": txn["item_name"], "payment_mode": txn["payment_mode"],
            })
            continue

        # 5. Amend Last Entry
        if intent == "AMEND_LAST":
            new_amt = ev.get("new_amount") if ev.get("new_amount") is not None else (amount if amount > 0 else None)
            amended = ledger.amend_last_transaction(
                new_amount=new_amt,
                new_paid_amount=ev.get("paid_amount"),
                new_credit_amount=ev.get("credit_amount"),
                new_customer_name=cust_raw or None,
                store_id=sid,
            )
            if amended:
                reply = vp.build_soundbox_reply("AMEND_LAST", amended, detected_lang, quiet_mode)
                if reply:
                    soundbox_texts.append(reply)
                    soundbox_en_texts.append(vp.build_soundbox_english("AMEND_LAST", amended, quiet_mode))
                wa = _append_whatsapp(rt, wb.build_owner_amend_or_undo_alert("AMEND", amended, detected_lang), tts_enabled)
                new_wa_messages.append(wa)
                ledger.log_session_event(
                    source, cleaned_in, intent, f"amended_txn={amended['txn_id']} (₹{amended['old_amount']} -> ₹{amended['new_amount']})",
                    detected_lang, provider, en_transcript, store_id=sid,
                )
                results.append({"intent": intent, "status": "amended", "details": amended})
            else:
                results.append({"intent": intent, "status": "no_txn_to_amend"})
            continue

        # 6. Undo Last Entry
        if intent == "UNDO_LAST":
            undone = ledger.undo_last_transaction(store_id=sid)
            if undone:
                last_txn = _get_last_txn(sid)
                if last_txn and last_txn.get("txn_id") == undone["voided_txn_id"]:
                    _set_last_txn(sid, None)
                reply = vp.build_soundbox_reply("UNDO_LAST", undone, detected_lang, quiet_mode)
                if reply:
                    soundbox_texts.append(reply)
                    soundbox_en_texts.append(vp.build_soundbox_english("UNDO_LAST", undone, quiet_mode))
                wa = _append_whatsapp(rt, wb.build_owner_amend_or_undo_alert("UNDO", undone, detected_lang), tts_enabled)
                new_wa_messages.append(wa)
                ledger.log_session_event(
                    source, cleaned_in, intent, f"voided_txn={undone['voided_txn_id']} (₹{undone['amount']})",
                    detected_lang, provider, en_transcript, store_id=sid,
                )
                results.append({"intent": intent, "status": "undone", "details": undone})
            else:
                results.append({"intent": intent, "status": "no_txn_to_undo"})
            continue

        # 7. Export GSTR-1 Table 12 CSV
        if intent == "EXPORT_GST":
            csv_text = ledger.export_gstr1_table12_csv(store_id=sid)
            wa = _append_whatsapp(rt, wb.build_auditor_gst_message(csv_text, detected_lang), tts_enabled)
            new_wa_messages.append(wa)
            reply = vp.build_soundbox_reply("EXPORT_GST", {}, detected_lang, quiet_mode)
            if reply:
                soundbox_texts.append(reply)
                soundbox_en_texts.append(vp.build_soundbox_english("EXPORT_GST", {}, quiet_mode))
            ledger.log_session_event(source, cleaned_in, intent, "sent_gstr1_to_auditor", detected_lang, provider, en_transcript, store_id=sid)
            results.append({"intent": intent, "status": "gst_sent"})
            continue

        # 7b. Owner Voice Query: Today's Sales Summary
        if intent == "QUERY_SUMMARY":
            summary = ledger.get_closing_summary(weather=weather, store_id=sid)
            reply = vp.build_soundbox_reply("QUERY_SUMMARY", summary, detected_lang, quiet_mode=False)
            reply_en = vp.build_soundbox_english("QUERY_SUMMARY", summary, quiet_mode=False)
            if reply:
                soundbox_texts.append(reply)
                soundbox_en_texts.append(reply_en)
            ledger.log_session_event(
                source, cleaned_in, intent,
                f"spoken_summary · Sales ₹{int(round(summary['total_sales']))} · Udhaar ₹{int(round(summary['new_udhaar']))}",
                detected_lang, provider, en_transcript, store_id=sid,
            )
            results.append({"intent": intent, "status": "answered", "details": summary})
            continue

        # 7c. Owner Voice Query: Customer Balance Lookup
        if intent == "QUERY_CUSTOMER_BALANCE":
            res = ledger.resolve_customer(cust_raw, store_id=sid)
            if res["status"] == "exact":
                cust = res["customer"]
                info = {"customer_name": cust["name"], "balance": float(cust["balance"])}
            else:
                info = {"customer_name": cust_raw or "Customer", "balance": 0.0}
            reply = vp.build_soundbox_reply("QUERY_CUSTOMER_BALANCE", info, detected_lang, quiet_mode=False)
            reply_en = vp.build_soundbox_english("QUERY_CUSTOMER_BALANCE", info, quiet_mode=False)
            if reply:
                soundbox_texts.append(reply)
                soundbox_en_texts.append(reply_en)
            ledger.log_session_event(
                source, cleaned_in, intent,
                f"balance_lookup · {info['customer_name']} = ₹{info['balance']}",
                detected_lang, provider, en_transcript, store_id=sid,
            )
            results.append({"intent": intent, "status": "answered", "details": info})
            continue

        # 8. Guardrail: High-Value Transaction (> ₹5,000)
        if amount > 5000.0 and intent in ("SALE", "CREDIT_UDHAAR"):
            _set_pending(sid, {
                "type": "HIGH_VALUE_CONFIRM", "epoch": time.time(), "lang": detected_lang,
                "event": {
                    "intent": intent, "item_name": item_name, "sku_id": sku_id, "qty": qty,
                    "amount": amount, "customer_name": cust_raw, "payment_mode": payment_mode,
                    "paid_amount": ev.get("paid_amount"), "credit_amount": ev.get("credit_amount"),
                    "raw_transcript": cleaned_in, "weather": weather,
                },
            })
            reply = vp.build_soundbox_reply("HIGH_VALUE_CONFIRM", {"amount": amount}, detected_lang, quiet_mode=False)
            if reply:
                soundbox_texts.append(reply)
                soundbox_en_texts.append(vp.build_soundbox_english("HIGH_VALUE_CONFIRM", {"amount": amount}, quiet_mode=False))
            ledger.log_session_event(source, cleaned_in, "HIGH_VALUE_CONFIRM", f"paused_amount=₹{amount}", detected_lang, provider, en_transcript, store_id=sid)
            results.append({"intent": "HIGH_VALUE_CONFIRM", "status": "confirmation_required", "amount": amount})
            continue

        # 9. Guardrail: Duplicate Customer Disambiguation
        resolved_cust_name = cust_raw
        if cust_raw and intent in ("CREDIT_UDHAAR", "OFFSET_ADJUSTMENT", "UDHAAR_REPAID"):
            res = ledger.resolve_customer(cust_raw, store_id=sid)
            if res["status"] == "ambiguous":
                match_names = [m["name"] for m in res["matches"]]
                _set_pending(sid, {
                    "type": "AMBIGUOUS_CUSTOMER", "epoch": time.time(), "lang": detected_lang,
                    "matches": match_names,
                    "event": {
                        "intent": intent, "item_name": item_name, "sku_id": sku_id, "qty": qty,
                        "amount": amount, "customer_name": cust_raw, "payment_mode": payment_mode,
                        "paid_amount": ev.get("paid_amount"), "credit_amount": ev.get("credit_amount"),
                        "raw_transcript": cleaned_in, "weather": weather,
                    },
                })
                reply = vp.build_soundbox_reply("AMBIGUOUS_CUSTOMER", {"customer_name": cust_raw, "matches": match_names}, detected_lang, quiet_mode=False)
                if reply:
                    soundbox_texts.append(reply)
                    soundbox_en_texts.append(vp.build_soundbox_english("AMBIGUOUS_CUSTOMER", {"customer_name": cust_raw, "matches": match_names}, quiet_mode=False))
                ledger.log_session_event(source, cleaned_in, "AMBIGUOUS_CUSTOMER", f"matches={match_names}", detected_lang, provider, en_transcript, store_id=sid)
                results.append({"intent": "AMBIGUOUS_CUSTOMER", "status": "clarification_required", "matches": match_names})
                continue
            elif res["status"] == "exact":
                resolved_cust_name = res["customer"]["name"]
            elif res["status"] == "new":
                resolved_cust_name = res["name"]

        # 10. Standard Financial Write
        txn = ledger.record_transaction(
            intent=intent, item_name=item_name, amount=amount,
            sku_id=sku_id, qty=qty, customer_name=resolved_cust_name,
            payment_mode=payment_mode, paid_amount=ev.get("paid_amount"),
            credit_amount=ev.get("credit_amount"), raw_transcript=cleaned_in,
            language=detected_lang, weather=weather, store_id=sid,
        )
        if intent in ("SALE", "CREDIT_UDHAAR", "OFFSET_ADJUSTMENT"):
            _clear_buffered_orders(rt)
        _set_last_txn(sid, {
            "txn_id": txn["txn_id"], "item_name": txn["item_name"],
            "amount": txn["amount"], "payment_mode": txn["payment_mode"], "epoch": time.time(),
        })
        rt["recent_context"].append({
            "epoch": time.time(), "ts": datetime.now(_IST).strftime("%H:%M:%S"),
            "transcript": cleaned_in, "intent": intent, "txn_id": txn["txn_id"],
            "amount": amount, "item_name": txn["item_name"], "payment_mode": txn["payment_mode"],
        })

        reply = vp.build_soundbox_reply(intent, txn, detected_lang, quiet_mode)
        if reply:
            soundbox_texts.append(reply)
            soundbox_en_texts.append(vp.build_soundbox_english(intent, txn, quiet_mode))

        if intent in ("CREDIT_UDHAAR", "OFFSET_ADJUSTMENT", "UDHAAR_REPAID", "RETURN_REFUND"):
            wa_owner = _append_whatsapp(rt, wb.build_owner_txn_alert(txn, detected_lang), tts_enabled)
            new_wa_messages.append(wa_owner)
            if resolved_cust_name and intent in ("CREDIT_UDHAAR", "UDHAAR_REPAID"):
                wa_cust = _append_whatsapp(rt, wb.build_customer_receipt(txn, detected_lang), tts_enabled)
                new_wa_messages.append(wa_cust)

        ledger.log_session_event(
            source, cleaned_in, intent,
            f"txn_id={txn['txn_id']} · {txn['item_name']} · ₹{txn['amount']} ({txn['payment_mode']})",
            detected_lang, provider, en_transcript, store_id=sid,
        )
        results.append({"intent": intent, "status": "recorded", "details": txn})

    soundbox_text = " ".join(soundbox_texts).strip()
    soundbox_english = " ".join(t for t in soundbox_en_texts if t).strip()
    soundbox_audio_b64 = vp.synthesize_speech_b64(soundbox_text, detected_lang) if (soundbox_text and tts_enabled) else None

    return {
        "store_id": sid,
        "transcript": cleaned_in,
        "english_transcript": en_transcript,
        "language": detected_lang,
        "provider": provider,
        "results": results,
        "soundbox_text": soundbox_text,
        "soundbox_english": soundbox_english,
        "soundbox_audio_b64": soundbox_audio_b64,
        "new_whatsapp_messages": new_wa_messages,
        "state": ledger.get_full_state(store_id=sid),
    }


@app.get("/")
def serve_home():
    index_path = os.path.join("static", "index.html")
    if os.path.exists(index_path):
        return FileResponse(index_path)
    return PlainTextResponse("Kural AI backend is running.")


@app.get("/health")
def health_check():
    return {
        "status": "ok",
        "db": ledger.get_db_status(),
        "gemini_live_model": gemini_live.GEMINI_LIVE_MODEL,
        **vp.get_provider_status(),
    }

@app.get("/api/stores")
def api_list_stores():
    return {"stores": ledger.list_stores(), "db_status": ledger.get_db_status()}


@app.get("/api/pilot-retention")
def api_pilot_retention():
    return ledger.get_pilot_retention_report()


@app.get("/api/state")
def get_state(store_id: str = ledger.DEFAULT_STORE_ID):
    rt = _get_store_runtime(store_id)
    return {
        "provider_status": vp.get_provider_status(),
        "whatsapp_messages": rt["whatsapp_feed"],
        **ledger.get_full_state(store_id=store_id),
    }


@app.post("/api/voice-text")
async def handle_voice_text(req: TextUtteranceRequest):
    payload = process_transcript(
        transcript=req.transcript, lang=req.lang, wake_word_only=req.wake_word_only,
        quiet_mode=req.quiet_mode, source=req.source, weather=req.weather,
        bypass_wake_word=req.bypass_wake_word, tts_enabled=req.tts_enabled,
        store_id=req.store_id,
    )
    await manager.broadcast({"type": "voice_update", **payload})
    return payload


@app.post("/api/voice-audio")
async def handle_voice_audio(
    audio: UploadFile = File(...),
    lang: str = Form("ta-IN"),
    wake_word_only: bool = Form(False),
    quiet_mode: bool = Form(False),
    source: str = Form("soundbox"),
    weather: str = Form("Normal"),
    store_id: str = Form(ledger.DEFAULT_STORE_ID),
):
    audio_bytes = await audio.read()
    if not audio_bytes or len(audio_bytes) < 1000:
        return {"store_id": store_id, "transcript": "", "results": [{"intent": "CHATTER", "status": "too_short"}], "soundbox_text": ""}

    t0 = time.time()
    transcript, detected_lang, stt_provider = vp.transcribe_audio(audio_bytes, audio.filename or "clip.wav", language_code=lang)
    t1 = time.time()

    if not transcript:
        print(f"[Kural Timing] STT={t1 - t0:.2f}s | Empty ({stt_provider})")
        return {
            "store_id": store_id,
            "transcript": "",
            "provider": stt_provider,
            "results": [{"intent": "CHATTER", "status": "no_speech_or_error"}],
            "soundbox_text": "",
            "note": f"No speech detected ({stt_provider}). Check mic or use Quick Dictate.",
        }

    payload = process_transcript(
        transcript=transcript,
        lang=lang if (lang in vp.SUPPORTED_LANGS) else (detected_lang or "en-IN"),
        wake_word_only=wake_word_only,
        quiet_mode=quiet_mode,
        source=source,
        weather=weather,
        tts_enabled=True,
        store_id=store_id,
    )
    t2 = time.time()
    print(f"[Kural Timing] Store={store_id} | STT={t1 - t0:.2f}s | LLM+TTS={t2 - t1:.2f}s | Total={t2 - t0:.2f}s")

    payload["stt_provider"] = stt_provider
    await manager.broadcast({"type": "voice_update", **payload})
    return payload


@app.post("/api/closing-digest")
async def trigger_closing_digest(
    lang: str = "ta-IN",
    weather: str = "Normal",
    store_id: str = ledger.DEFAULT_STORE_ID,
):
    rt = _get_store_runtime(store_id)
    summary = ledger.get_closing_summary(weather=weather, store_id=store_id)
    msg = _append_whatsapp(rt, wb.build_closing_digest(summary, lang=lang), tts_enabled=True)
    ledger.record_pilot_event(store_id=store_id, digest_played_delta=1)
    await manager.broadcast({
        "type": "whatsapp_push", "store_id": store_id, "message": msg,
        "state": ledger.get_full_state(store_id=store_id),
    })
    return {"store_id": store_id, "message": msg, "summary": summary}


@app.post("/api/send-reminder/{customer_name}")
async def send_customer_reminder(
    customer_name: str,
    lang: str = "ta-IN",
    store_id: str = ledger.DEFAULT_STORE_ID,
):
    rt = _get_store_runtime(store_id)
    res = ledger.resolve_customer(customer_name, store_id=store_id)
    if res["status"] != "exact":
        raise HTTPException(status_code=404, detail=f"Customer '{customer_name}' not found uniquely.")
    cust = res["customer"]
    bal = float(cust["balance"])
    if bal <= 0:
        raise HTTPException(status_code=400, detail=f"{cust['name']} has no pending udhaar (balance: ₹{bal}).")
    chosen_lang = lang or cust.get("language", "ta-IN")
    msg = _append_whatsapp(rt, wb.build_polite_customer_reminder(cust["name"], bal, lang=chosen_lang), tts_enabled=True)
    await manager.broadcast({"type": "whatsapp_push", "store_id": store_id, "message": msg})
    return {"store_id": store_id, "message": msg}


@app.post("/api/trigger-gst-whatsapp")
async def trigger_gst_whatsapp(
    lang: str = "ta-IN",
    store_id: str = ledger.DEFAULT_STORE_ID,
):
    rt = _get_store_runtime(store_id)
    csv_text = ledger.export_gstr1_table12_csv(store_id=store_id)
    msg = _append_whatsapp(rt, wb.build_auditor_gst_message(csv_text, lang=lang), tts_enabled=False)
    await manager.broadcast({"type": "whatsapp_push", "store_id": store_id, "message": msg})
    return {"store_id": store_id, "message": msg}


@app.get("/api/export-gstr1")
def download_gstr1_csv(store_id: str = ledger.DEFAULT_STORE_ID):
    csv_text = ledger.export_gstr1_table12_csv(store_id=store_id)
    return PlainTextResponse(
        content=csv_text, media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="GSTR1_Table12_B2C_{store_id}.csv"'},
    )


@app.get("/api/export-session-log")
def download_session_log(store_id: str = ledger.DEFAULT_STORE_ID):
    return JSONResponse(
        content=ledger.get_full_state(store_id=store_id),
        headers={"Content-Disposition": f'attachment; filename="kural_shop_test_{store_id}.json"'},
    )


@app.post("/api/clear-shop")
async def clear_shop(store_id: str = ledger.DEFAULT_STORE_ID):
    rt = _get_store_runtime(store_id)
    ledger.clear_shop_data(store_id=store_id)
    rt["recent_context"].clear()
    rt["whatsapp_feed"].clear()
    _set_pending(store_id, None)
    _set_last_txn(store_id, None)
    rt["last_soundbox_clip"]["text"] = ""
    rt["last_soundbox_clip"]["epoch"] = 0.0
    state = ledger.get_full_state(store_id=store_id)
    await manager.broadcast({"type": "reset", "store_id": store_id, "state": state})
    return {"status": "cleared_to_zero", "store_id": store_id, "state": state}


@app.post("/api/reset-demo")
async def reset_demo(store_id: str = ledger.DEFAULT_STORE_ID):
    ledger.init_db(force_reseed=True)
    RECENT_CONTEXT.clear()
    WHATSAPP_FEED.clear()
    _set_pending(ledger.DEFAULT_STORE_ID, None)
    _set_last_txn(ledger.DEFAULT_STORE_ID, None)
    LAST_SOUNDBOX_CLIP["text"] = ""
    LAST_SOUNDBOX_CLIP["epoch"] = 0.0
    for sid in list(STORE_RUNTIME.keys()):
        if sid != ledger.DEFAULT_STORE_ID:
            del STORE_RUNTIME[sid]
    state = ledger.get_full_state(store_id=store_id)
    await manager.broadcast({"type": "reset", "store_id": store_id, "state": state})
    return {"status": "demo_seeded", "store_id": store_id, "state": state}


@app.websocket("/ws/live")
async def websocket_endpoint(ws: WebSocket, store_id: str = ledger.DEFAULT_STORE_ID):
    await manager.connect(ws)
    rt = _get_store_runtime(store_id)
    try:
        await ws.send_json({
            "type": "init",
            "provider_status": vp.get_provider_status(),
            "whatsapp_messages": rt["whatsapp_feed"],
            **ledger.get_full_state(store_id=store_id),
        })
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(ws)

@app.websocket("/ws/gemini-live")
async def gemini_live_endpoint(
    ws: WebSocket,
    store_id: str = ledger.DEFAULT_STORE_ID,
    lang: str = "ta-IN",
):
    await gemini_live.handle_gemini_live_ws(ws, store_id=store_id, lang=lang)