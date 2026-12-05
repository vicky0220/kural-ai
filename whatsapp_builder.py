"""
Kural AI — Native-Language WhatsApp Message & Voice Note Builder
Generates Tamil (ta-IN) and Hindi (hi-IN) messages + TTS-ready native voice scripts
+ concise English judge translations for Owner, Customer, and Auditor threads.
"""

from datetime import datetime
from typing import Dict

import kirana_kb as kb

import gemini_live
def _now_time() -> str:
    return datetime.now().strftime("%I:%M %p")


def _fmt_rs(val: float) -> str:
    v = round(float(val), 2)
    return f"{int(v)}" if v.is_integer() else f"{v:.2f}"


def _effective_txn_amt(txn: Dict) -> float:
    total = float(txn.get("amount", 0) or 0)
    if txn.get("intent") == "CREDIT_UDHAAR":
        credit = float(txn.get("credit_amount") or 0)
        paid = float(txn.get("paid_amount") or 0)
        if credit > 0:
            return credit
        if 0 < paid < total:
            return round(total - paid, 2)
    return total


def build_owner_txn_alert(txn: Dict, lang: str = "ta-IN", shop_name: str = "Kural Kirana") -> Dict:
    intent = txn.get("intent", "")
    cust = txn.get("customer_name") or "Customer"
    item = txn.get("item_name") or "Item"
    amt = _fmt_rs(_effective_txn_amt(txn))
    bal_after = txn.get("customer_balance_after")
    bal_str = _fmt_rs(abs(bal_after)) if bal_after is not None else "0"

    if intent == "CREDIT_UDHAAR":
        en = f"Credit Logged — {cust}: {item} (₹{amt}). Total due: ₹{bal_str}."
    elif intent == "OFFSET_ADJUSTMENT":
        en_status = f"Shop owes ₹{bal_str}" if (bal_after or 0) < 0 else f"Customer owes ₹{bal_str}"
        en = f"Old-Balance Offset — {cust}: {item} (₹{amt}). Updated balance: {en_status}."
    elif intent == "UDHAAR_REPAID":
        en = f"Credit Repaid — {cust} paid ₹{amt}. Remaining due: ₹{bal_str}."
    else:
        en = f"{shop_name} — {item}: ₹{amt} ({txn.get('payment_mode', 'CASH')})."

    if lang == "hi-IN":
        if intent == "CREDIT_UDHAAR":
            text = (
                f"📒 *उधार दर्ज हुआ*\n"
                f"ग्राहक: *{cust}*\n"
                f"सामान: {item}\n"
                f"नया उधार: *₹{amt}*\n"
                f"कुल बकाया: *₹{bal_str}*\n"
                f"_गलती सुधारने के लिए यहाँ वॉइस नोट भेजें।_"
            )
            voice = f"{cust} के खाते में {amt} रुपये उधार दर्ज हुए। कुल बकाया {bal_str} रुपये है।"
        elif intent == "OFFSET_ADJUSTMENT":
            status = f"दुकान को ₹{bal_str} देने हैं" if (bal_after or 0) < 0 else f"ग्राहक पर ₹{bal_str} बकाया"
            text = (
                f"🔄 *पुराने हिसाब में एडजस्टमेंट*\n"
                f"ग्राहक: *{cust}*\n"
                f"सामान: {item} (₹{amt})\n"
                f"नया बैलेंस: *{status}*"
            )
            voice = f"{cust} के पुराने हिसाब से {amt} रुपये एडजस्ट हुए। अब {status}।"
        elif intent == "UDHAAR_REPAID":
            text = (
                f"✅ *उधार भुगतान प्राप्त*\n"
                f"ग्राहक: *{cust}*\n"
                f"प्राप्त राशि: *₹{amt}*\n"
                f"बकाया बैलेंस: *₹{bal_str}*"
            )
            voice = f"{cust} से {amt} रुपये प्राप्त हुए। अब बकाया {bal_str} रुपये है।"
        else:
            text = f"🧾 *{shop_name}* — {item}: ₹{amt} ({txn.get('payment_mode', 'CASH')})"
            voice = f"{item} {amt} रुपये दर्ज हुए।"
    else:
        if intent == "CREDIT_UDHAAR":
            text = (
                f"📒 *கடன் கணக்கு பதிவு*\n"
                f"வாடிக்கையாளர்: *{cust}*\n"
                f"பொருள்: {item}\n"
                f"புதிய கடன்: *₹{amt}*\n"
                f"மொத்த பாக்கி: *₹{bal_str}*\n"
                f"_மாற்றம் செய்ய இங்கே வாய்ஸ் நோட் அனுப்பவும்._"
            )
            voice = f"{cust} கணக்கில் {amt} ரூபாய் கடன் சேர்க்கப்பட்டது. மொத்த பாக்கி {bal_str} ரூபாய்."
        elif intent == "OFFSET_ADJUSTMENT":
            status = f"கடை தர வேண்டியது ₹{bal_str}" if (bal_after or 0) < 0 else f"வாடிக்கையாளர் பாக்கி ₹{bal_str}"
            text = (
                f"🔄 *பழைய கணக்கு சரிபார்ப்பு*\n"
                f"வாடிக்கையாளர்: *{cust}*\n"
                f"பொருள்: {item} (₹{amt})\n"
                f"தற்போதைய இருப்பு: *{status}*"
            )
            voice = f"{cust} பழைய கணக்கில் {amt} ரூபாய் கழிக்கப்பட்டது. இப்போது {status}."
        elif intent == "UDHAAR_REPAID":
            text = (
                f"✅ *கடன் தொகை வரவு*\n"
                f"வாடிக்கையாளர்: *{cust}*\n"
                f"வரவு: *₹{amt}*\n"
                f"மீதி பாக்கி: *₹{bal_str}*"
            )
            voice = f"{cust} கணக்கில் {amt} ரூபாய் வரவு வைக்கப்பட்டது. மீதி பாக்கி {bal_str} ரூபாய்."
        else:
            text = f"🧾 *{shop_name}* — {item}: ₹{amt} ({txn.get('payment_mode', 'CASH')})"
            voice = f"{item} {amt} ரூபாய் பதிவு செய்யப்பட்டது."

    return {
        "thread": "owner",
        "sender": "Kural AI",
        "time": _now_time(),
        "language": lang,
        "text": text,
        "english_translation": en,
        "voice_note_script": voice,
        "generate_voice_note": False,
    }


def build_owner_amend_or_undo_alert(action: str, details: Dict, lang: str = "ta-IN") -> Dict:
    item = details.get("item_name", "Item")
    if action == "AMEND":
        old_a = _fmt_rs(details.get("old_amount", 0))
        new_a = _fmt_rs(details.get("new_amount", 0))
        en = f"Entry Updated — {item}: ₹{old_a} → ₹{new_a}."
        if lang == "hi-IN":
            text = f"✏️ *हिसाब अपडेट हुआ*\n{item}: ₹{old_a} ➡️ *₹{new_a}*"
            voice = f"{item} का हिसाब {old_a} से बदलकर {new_a} रुपये कर दिया गया है।"
        else:
            text = f"✏️ *கணக்கு மாற்றப்பட்டது*\n{item}: ₹{old_a} ➡️ *₹{new_a}*"
            voice = f"{item} கணக்கு {old_a} ரூபாயிலிருந்து {new_a} ரூபாயாக மாற்றப்பட்டது."
    else:
        amt = _fmt_rs(details.get("amount", 0))
        en = f"Last Entry Undone — {item} (₹{amt}) reversed."
        if lang == "hi-IN":
            text = f"↩️ *आखिरी एंट्री रद्द (Undo)*\n{item} (₹{amt}) हटा दिया गया है।"
            voice = f"{item} के {amt} रुपये की आखिरी एंट्री रद्द कर दी गई है।"
        else:
            text = f"↩️ *கடைசி பதிவு நீக்கப்பட்டது (Undo)*\n{item} (₹{amt}) ரத்து செய்யப்பட்டது."
            voice = f"{item} {amt} ரூபாய் கடைசி பதிவு நீக்கப்பட்டது."

    return {
        "thread": "owner",
        "sender": "Kural AI",
        "time": _now_time(),
        "language": lang,
        "text": text,
        "english_translation": en,
        "voice_note_script": voice,
        "generate_voice_note": False,
    }


def build_closing_digest(summary: Dict, lang: str = "ta-IN") -> Dict:
    total = _fmt_rs(summary.get("total_sales", 0))
    cash = _fmt_rs(summary.get("cash_sales", 0))
    upi = _fmt_rs(summary.get("upi_sales", 0))
    new_udhaar = _fmt_rs(summary.get("new_udhaar", 0))
    repaid = _fmt_rs(summary.get("udhaar_repaid", 0))
    trapped = _fmt_rs(summary.get("total_trapped_udhaar", 0))
    lost_cnt = summary.get("lost_sales_count", 0)
    lost_val = _fmt_rs(summary.get("lost_sales_value", 0))
    peak = summary.get("peak_hour", "—")
    weather = summary.get("weather", "Normal")
    festival_nudge = kb.get_active_festival_nudge(lang=lang, weather=weather)

    low_items = summary.get("low_stock_items", [])
    lost_items = summary.get("lost_items", [])
    en_low = ", ".join(i["name"] for i in low_items[:3]) or "None"
    en_lost = ", ".join(dict.fromkeys(l["item_name"] for l in lost_items[:3])) or "None"
    en_alert = kb.get_active_festival_nudge_en(lang=lang, weather=weather)
    en = (
        f"9 PM Closing Digest — Sales: ₹{total} (Cash ₹{cash} | UPI ₹{upi}) · "
        f"New Credit: ₹{new_udhaar} · Repaid: ₹{repaid} · Total Pending: ₹{trapped} · "
        f"Lost Sales: {lost_cnt} (~₹{lost_val}; {en_lost}) · Low Stock: {en_low} · "
        f"Peak: {peak}. {en_alert}"
    )

    if lang == "hi-IN":
        low_names = ", ".join(i.get("hindi_name") or i["name"] for i in low_items[:4]) or "कोई नहीं"
        lost_names = ", ".join(dict.fromkeys(l["item_name"] for l in lost_items[:3])) or "कोई नहीं"
        text = (
            f"🌙 *रात 9 बजे का दुकान सारांश*\n"
            f"━━━━━━━━━━━━━━━\n"
            f"💰 कुल बिक्री: *₹{total}* (कैश ₹{cash} | UPI ₹{upi})\n"
            f"📒 नया उधार: *₹{new_udhaar}* | उधार वापसी: *₹{repaid}*\n"
            f"⏳ कुल बाहर फंसा उधार: *₹{trapped}*\n"
            f"📉 छूटी हुई बिक्री (स्टॉक नहीं): *{lost_cnt} बार (~₹{lost_val} नुकसान)*\n"
            f"   ↳ मांगे गए सामान: {lost_names}\n"
            f"📦 कम स्टॉक अलर्ट: {low_names}\n"
            f"⏰ सबसे ज़्यादा भीड़: {peak}\n"
            f"━━━━━━━━━━━━━━━\n"
            f"{festival_nudge}\n"
            f"_कोई सुधार करना हो तो यहीं वॉइस नोट भेजें।_"
        )
        voice = (
            f"नमस्ते। आज की कुल बिक्री {total} रुपये रही, जिसमें कैश {cash} और यूपीआई {upi} रुपये हैं। "
            f"आज {new_udhaar} रुपये का नया उधार लिखा गया और {repaid} रुपये वापस आए। "
            f"स्टॉक न होने के कारण {lost_cnt} ग्राहकों की लगभग {lost_val} रुपये की बिक्री छूटी। "
            f"कम स्टॉक में {low_names} शामिल हैं।"
        )
    elif lang == "te-IN":
        low_names = ", ".join(i["name"] for i in low_items[:4]) or "ఏదీ లేదు"
        lost_names = ", ".join(dict.fromkeys(l["item_name"] for l in lost_items[:3])) or "ఏదీ లేదు"
        text = (
            f"🌙 *రాత్రి 9 గంటల షాప్ లెక్క సారాంశం*\n"
            f"━━━━━━━━━━━━━━━\n"
            f"💰 మొత్తం అమ్మకాలు: *₹{total}* (నగదు ₹{cash} | UPI ₹{upi})\n"
            f"📒 కొత్త అప్పు: *₹{new_udhaar}* | అప్పు వసూలు: *₹{repaid}*\n"
            f"⏳ మొత్తం బాకీ: *₹{trapped}*\n"
            f"📉 తప్పిన అమ్మకాలు (స్టాక్ లేదు): *{lost_cnt} సార్లు (~₹{lost_val})*\n"
            f"   ↳ అడిగిన సరుకులు: {lost_names}\n"
            f"📦 తక్కువ స్టాక్: {low_names}\n"
            f"⏰ ఎక్కువ రద్దీ సమయం: {peak}\n"
            f"━━━━━━━━━━━━━━━\n"
            f"{festival_nudge}\n"
            f"_ఏదైనా మార్పు కావాలంటే ఇక్కడే వాయిస్ నోట్ పంపండి._"
        )
        voice = (
            f"నమస్కారం. ఈరోజు మొత్తం అమ్మకాలు {total} రూపాయలు. నగదు {cash} రూపాయలు, యూపీఐ {upi} రూపాయలు. "
            f"కొత్త అప్పు {new_udhaar} రూపాయలు, వసూలు {repaid} రూపాయలు. "
            f"స్టాక్ లేకపోవడం వల్ల {lost_cnt} సార్లు సుమారు {lost_val} రూపాయల అమ్మకాలు తప్పాయి. "
            f"తక్కువ స్టాక్: {low_names}."
        )
    elif lang == "mr-IN":
        low_names = ", ".join(i["name"] for i in low_items[:4]) or "काही नाही"
        lost_names = ", ".join(dict.fromkeys(l["item_name"] for l in lost_items[:3])) or "काही नाही"
        text = (
            f"🌙 *रात्री ९ वाजताचा दुकान हिशोब*\n"
            f"━━━━━━━━━━━━━━━\n"
            f"💰 एकूण विक्री: *₹{total}* (रोख ₹{cash} | UPI ₹{upi})\n"
            f"📒 नवीन उधार: *₹{new_udhaar}* | उधार वसुली: *₹{repaid}*\n"
            f"⏳ एकूण थकबाकी: *₹{trapped}*\n"
            f"📉 हुकलेली विक्री (स्टॉक नाही): *{lost_cnt} वेळा (~₹{lost_val})*\n"
            f"   ↳ मागितलेला माल: {lost_names}\n"
            f"📦 कमी स्टॉक अलर्ट: {low_names}\n"
            f"⏰ सर्वाधिक गर्दीची वेळ: {peak}\n"
            f"━━━━━━━━━━━━━━━\n"
            f"{festival_nudge}\n"
            f"_काही बदल करायचा असल्यास येथे व्हॉइस नोट पाठवा._"
        )
        voice = (
            f"नमस्कार. आजची एकूण विक्री {total} रुपये झाली, ज्यात रोख {cash} आणि यूपीआय {upi} रुपये आहेत. "
            f"नवीन उधार {new_udhaar} रुपये आणि वसुली {repaid} रुपये झाली. "
            f"स्टॉक नसल्यामुळे {lost_cnt} वेळा सुमारे {lost_val} रुपयांची विक्री हुकली. "
            f"कमी स्टॉक: {low_names}."
        )
    elif lang == "ml-IN":
        low_names = ", ".join(i["name"] for i in low_items[:4]) or "ഒന്നുമില്ല"
        lost_names = ", ".join(dict.fromkeys(l["item_name"] for l in lost_items[:3])) or "ഒന്നുമില്ല"
        text = (
            f"🌙 *രാത്രി 9 മണി കട കണക്ക് സംഗ്രഹം*\n"
            f"━━━━━━━━━━━━━━━\n"
            f"💰 ആകെ വിൽപ്പന: *₹{total}* (ക്യാഷ് ₹{cash} | UPI ₹{upi})\n"
            f"📒 പുതിയ കടം: *₹{new_udhaar}* | കടം തിരികെ ലഭിച്ചത്: *₹{repaid}*\n"
            f"⏳ ആകെ ബാക്കി കടം: *₹{trapped}*\n"
            f"📉 നഷ്ടമായ വിൽപ്പന (സ്റ്റോക്ക് ഇല്ല): *{lost_cnt} തവണ (~₹{lost_val})*\n"
            f"   ↳ ചോദിച്ച സാധനങ്ങൾ: {lost_names}\n"
            f"📦 കുറഞ്ഞ സ്റ്റോക്ക്: {low_names}\n"
            f"⏰ തിരക്കേറിയ സമയം: {peak}\n"
            f"━━━━━━━━━━━━━━━\n"
            f"{festival_nudge}\n"
            f"_തിരുത്തലുകൾ ഉണ്ടെങ്കിൽ ഇവിടെ വോയ്സ് നോട്ട് അയക്കുക._"
        )
        voice = (
            f"നമസ്കാരം. ഇന്നത്തെ ആകെ വിൽപ്പന {total} രൂപ. ക്യാഷ് {cash} രൂപ, യുപിഐ {upi} രൂപ. "
            f"പുതിയ കടം {new_udhaar} രൂപ, തിരികെ ലഭിച്ചത് {repaid} രൂപ. "
            f"സ്റ്റോക്ക് ഇല്ലാത്തതിനാൽ {lost_cnt} തവണ ഏകദേശം {lost_val} രൂപയുടെ വിൽപ്പന നഷ്ടമായി."
        )
    elif lang == "kn-IN":
        low_names = ", ".join(i["name"] for i in low_items[:4]) or "ಯಾವುದೂ ಇಲ್ಲ"
        lost_names = ", ".join(dict.fromkeys(l["item_name"] for l in lost_items[:3])) or "ಯಾವುದೂ ಇಲ್ಲ"
        text = (
            f"🌙 *ರಾತ್ರಿ 9 ಗಂಟೆಯ ಅಂಗಡಿ ಲೆಕ್ಕ ಸಾರಾಂಶ*\n"
            f"━━━━━━━━━━━━━━━\n"
            f"💰 ಒಟ್ಟು ಮಾರಾಟ: *₹{total}* (ನಗದು ₹{cash} | UPI ₹{upi})\n"
            f"📒 ಹೊಸ ಸಾಲ: *₹{new_udhaar}* | ಸಾಲ ವಸೂಲಿ: *₹{repaid}*\n"
            f"⏳ ಒಟ್ಟು ಬಾಕಿ ಸಾಲ: *₹{trapped}*\n"
            f"📉 ತಪ್ಪಿದ ಮಾರಾಟ (ಸ್ಟಾಕ್ ಇಲ್ಲ): *{lost_cnt} ಬಾರಿ (~₹{lost_val})*\n"
            f"   ↳ ಕೇಳಿದ ವಸ್ತುಗಳು: {lost_names}\n"
            f"📦 ಕಡಿಮೆ ಸ್ಟಾಕ್: {low_names}\n"
            f"⏰ ಹೆಚ್ಚು ಜನದಟ್ಟಣೆ ಸಮಯ: {peak}\n"
            f"━━━━━━━━━━━━━━━\n"
            f"{festival_nudge}\n"
            f"_ಯಾವುದೇ ತಿದ್ದುಪಡಿ ಇದ್ದರೆ ಇಲ್ಲಿ ವಾಯ್ಸ್ ನೋಟ್ ಕಳುಹಿಸಿ._"
        )
        voice = (
            f"ನಮಸ್ಕಾರ. ಇಂದಿನ ಒಟ್ಟು ಮಾರಾಟ {total} ರೂಪಾಯಿ. ನಗದು {cash} ರೂಪಾಯಿ, ಯುಪಿಐ {upi} ರೂಪಾಯಿ. "
            f"ಹೊಸ ಸಾಲ {new_udhaar} ರೂಪಾಯಿ, ವಸೂಲಿ {repaid} ರೂಪಾಯಿ. "
            f"ಸ್ಟಾಕ್ ಇಲ್ಲದ ಕಾರಣ {lost_cnt} ಬಾರಿ ಸುಮಾರು {lost_val} ರೂಪಾಯಿ ಮಾರಾಟ ತಪ್ಪಿದೆ."
        )
    elif lang == "en-IN":
        text = (
            f"🌙 *9 PM Shop Closing Summary*\n"
            f"━━━━━━━━━━━━━━━\n"
            f"💰 Total Sales: *₹{total}* (Cash ₹{cash} | UPI ₹{upi})\n"
            f"📒 New Credit: *₹{new_udhaar}* | Repaid: *₹{repaid}*\n"
            f"⏳ Total Pending Udhaar: *₹{trapped}*\n"
            f"📉 Lost Sales (Out of Stock): *{lost_cnt} times (~₹{lost_val})*\n"
            f"   ↳ Requested items: {en_lost}\n"
            f"📦 Low Stock Alert: {en_low}\n"
            f"⏰ Peak Hour: {peak}\n"
            f"━━━━━━━━━━━━━━━\n"
            f"{festival_nudge}\n"
            f"_Send a voice note here if anything needs correction._"
        )
        voice = (
            f"Good evening. Today's total sales are {total} rupees, with {cash} in cash and {upi} via UPI. "
            f"New credit logged is {new_udhaar} rupees and {repaid} rupees was repaid. "
            f"Lost sales due to stockouts were {lost_cnt} times, worth about {lost_val} rupees."
        )
    else:
        low_names = ", ".join(i.get("tamil_name") or i["name"] for i in low_items[:4]) or "இல்லை"
        lost_names = ", ".join(dict.fromkeys(l["item_name"] for l in lost_items[:3])) or "இல்லை"
        text = (
            f"🌙 *இரவு 9 மணி கடை கணக்கு சுருக்கம்*\n"
            f"━━━━━━━━━━━━━━━\n"
            f"💰 மொத்த விற்பனை: *₹{total}* (ரொக்கம் ₹{cash} | UPI ₹{upi})\n"
            f"📒 புதிய கடன்: *₹{new_udhaar}* | கடன் வரவு: *₹{repaid}*\n"
            f"⏳ மொத்த நிலுவை கடன்: *₹{trapped}*\n"
            f"📉 தவறிய விற்பனை (ஸ்டாக் இல்லை): *{lost_cnt} முறை (~₹{lost_val} இழப்பு)*\n"
            f"   ↳ கேட்ட பொருட்கள்: {lost_names}\n"
            f"📦 குறைவான ஸ்டாக்: {low_names}\n"
            f"⏰ அதிக கூட்ட நேரம்: {peak}\n"
            f"━━━━━━━━━━━━━━━\n"
            f"{festival_nudge}\n"
            f"_ஏதேனும் திருத்தம் இருந்தால் இங்கே வாய்ஸ் நோட் அனுப்பவும்._"
        )
        voice = (
            f"வணக்கம். இன்றைய மொத்த விற்பனை {total} ரூபாய். ரொக்கம் {cash} ரூபாய், யுபிஐ {upi} ரூபாய். "
            f"புதிய கடன் {new_udhaar} ரூபாய், கடன் வரவு {repaid} ரூபாய். "
            f"ஸ்டாக் இல்லாததால் {lost_cnt} முறை சுமார் {lost_val} ரூபாய் விற்பனை தவறியது. "
            f"குறைவான ஸ்டாக்: {low_names}."
        )

    return {
        "thread": "owner",
        "sender": "Kural AI · 9 PM Digest",
        "time": "09:00 PM",
        "language": lang,
        "text": text,
        "english_translation": en,
        "voice_note_script": voice,
        "generate_voice_note": True,
    }


def build_customer_receipt(txn: Dict, lang: str = "ta-IN", shop_name: str = "Sri Murugan Stores") -> Dict:
    cust = txn.get("customer_name") or "Customer"
    item = txn.get("item_name") or "Item"
    amt = _fmt_rs(_effective_txn_amt(txn))
    bal = _fmt_rs(abs(txn.get("customer_balance_after") or 0))
    intent = txn.get("intent", "")

    if intent == "UDHAAR_REPAID":
        en = f"Receipt to {cust}: ₹{amt} received at {shop_name}. Remaining balance: ₹{bal}."
    else:
        en = f"Neutral Receipt to {cust}: {item} (₹{amt}) noted at {shop_name}. Total due: ₹{bal}."

    if lang == "hi-IN":
        if intent == "UDHAAR_REPAID":
            text = f"🙏 नमस्ते {cust} जी, *{shop_name}* में ₹{amt} प्राप्त हुए। धन्यवाद! आपका वर्तमान बकाया: *₹{bal}*।"
            voice = f"नमस्ते {cust} जी, {amt} रुपये प्राप्त हुए। आपका वर्तमान बकाया {bal} रुपये है। धन्यवाद।"
        else:
            text = f"🙏 नमस्ते {cust} जी, *{shop_name}* से {item} के *₹{amt}* आपके खाते में नोट किए गए हैं। कुल बकाया: *₹{bal}*।"
            voice = f"नमस्ते {cust} जी, {item} के {amt} रुपये आपके खाते में नोट किए गए हैं। कुल बकाया {bal} रुपये है।"
    else:
        if intent == "UDHAAR_REPAID":
            text = f"🙏 வணக்கம் {cust}, *{shop_name}* கடையில் ₹{amt} பெறப்பட்டது. நன்றி! மீதி பாக்கி: *₹{bal}*."
            voice = f"வணக்கம் {cust}, {amt} ரூபாய் பெறப்பட்டது. மீதி பாக்கி {bal} ரூபாய். நன்றி."
        else:
            text = f"🙏 வணக்கம் {cust}, *{shop_name}* கடையில் {item} (₹{amt}) கணக்கில் பதியப்பட்டது. மொத்த பாக்கி: *₹{bal}*."
            voice = f"வணக்கம் {cust}, {item} {amt} ரூபாய் கணக்கில் பதியப்பட்டது. மொத்த பாக்கி {bal} ரூபாய்."

    return {
        "thread": "customer",
        "sender": f"To: {cust}",
        "time": _now_time(),
        "language": lang,
        "text": text,
        "english_translation": en,
        "voice_note_script": voice,
        "generate_voice_note": False,
    }


def build_polite_customer_reminder(
    customer_name: str,
    balance: float,
    lang: str = "ta-IN",
    shop_name: str = "Sri Murugan Stores",
    upi_id: str = "srimurugan@okaxis",
) -> Dict:
    bal = _fmt_rs(balance)
    upi_link = f"upi://pay?pa={upi_id}&pn={shop_name.replace(' ', '%20')}&am={bal}&cu=INR"
    en = f"Polite Reminder to {customer_name}: Gentle reminder from {shop_name} for ₹{bal} balance, payable at shop or via UPI ({upi_id})."

    if lang == "hi-IN":
        text = (
            f"🙏 नमस्ते *{customer_name}* जी,\n"
            f"*{shop_name}* से एक छोटा सा अनुरोध है। आपके खाते में *₹{bal}* का बकाया है।\n"
            f"जब भी आपको सुविधा हो, कृपया दुकान पर या नीचे दिए UPI से भेज दें:\n"
            f"💳 UPI: `{upi_id}`\n"
            f"🔗 {upi_link}\n"
            f"यदि आपने पहले ही भुगतान कर दिया है, तो कृपया इस संदेश को अनदेखा करें। धन्यवाद!"
        )
        voice = (
            f"नमस्ते {customer_name} जी, {shop_name} से विनम्र निवेदन है। "
            f"आपके खाते में {bal} रुपये बकाया हैं। "
            f"जब भी आपको सुविधा हो, कृपया दुकान पर या यूपीआई से भुगतान कर दें। धन्यवाद।"
        )
    else:
        text = (
            f"🙏 வணக்கம் *{customer_name}* அவர்களே,\n"
            f"*{shop_name}* கடையிலிருந்து அன்பான நினைவூட்டல். உங்கள் கணக்கில் *₹{bal}* பாக்கி உள்ளது.\n"
            f"உங்களுக்கு வசதியான நேரத்தில் கடையிலோ அல்லது கீழே உள்ள UPI மூலமாகவோ செலுத்தலாம்:\n"
            f"💳 UPI: `{upi_id}`\n"
            f"🔗 {upi_link}\n"
            f"ஏற்கனவே செலுத்தி இருந்தால் இந்த செய்தியை தவிர்க்கவும். மிக்க நன்றி!"
        )
        voice = (
            f"வணக்கம் {customer_name} அவர்களே, {shop_name} கடையிலிருந்து அன்பான நினைவூட்டல். "
            f"உங்கள் கணக்கில் {bal} ரூபாய் பாக்கி உள்ளது. "
            f"உங்களுக்கு வசதியான நேரத்தில் கடையிலோ யுபிஐ மூலமாகவோ செலுத்தலாம். நன்றி."
        )

    return {
        "thread": "customer",
        "sender": f"Polite Reminder → {customer_name}",
        "time": _now_time(),
        "language": lang,
        "text": text,
        "english_translation": en,
        "voice_note_script": voice,
        "generate_voice_note": True,
    }


def build_auditor_gst_message(csv_text: str, lang: str = "ta-IN") -> Dict:
    lines = [l for l in csv_text.strip().splitlines() if l.strip()]
    hsn_rows = max(0, len(lines) - 1)
    total_val = 0.0
    total_tax = 0.0
    for row in lines[1:]:
        parts = row.split(",")
        if len(parts) >= 10:
            try:
                total_val += float(parts[4])
                total_tax += float(parts[8]) + float(parts[9])
            except ValueError:
                pass

    val_s = _fmt_rs(total_val)
    tax_s = _fmt_rs(total_tax)
    month_label = datetime.now().strftime("%b %Y")
    en = f"Auditor GSTR-1 Table 12 (B2C HSN Summary) for {month_label}: {hsn_rows} HSN rows · Total outward value ₹{val_s} · Total GST (CGST+SGST) ₹{tax_s}."

    if lang == "hi-IN":
        text = (
            f"📊 *GSTR-1 Table 12 (B2C HSN Summary) — {month_label}*\n"
            f"कुल HSN पंक्तियाँ: *{hsn_rows}*\n"
            f"कुल आउटवर्ड बिक्री: *₹{val_s}*\n"
            f"कुल GST (CGST + SGST): *₹{tax_s}*\n"
            f"📎 फाइल: `GSTR1_Table12_B2C_{month_label.replace(' ', '_')}.csv`"
        )
        voice = f"ऑडिटर को {month_label} की जीएसटी आर वन एचएसएन फाइल भेज दी गई है। कुल बिक्री {val_s} रुपये है।"
    else:
        text = (
            f"📊 *GSTR-1 Table 12 (B2C HSN Summary) — {month_label}*\n"
            f"மொத்த HSN வரிசைகள்: *{hsn_rows}*\n"
            f"மொத்த விற்பனை மதிப்பு: *₹{val_s}*\n"
            f"மொத்த GST (CGST + SGST): *₹{tax_s}*\n"
            f"📎 கோப்பு: `GSTR1_Table12_B2C_{month_label.replace(' ', '_')}.csv`"
        )
        voice = f"ஆடிட்டருக்கு {month_label} மாத ஜிஎஸ்டி அறிக்கை அனுப்பப்பட்டது. மொத்த விற்பனை {val_s} ரூபாய்."

    return {
        "thread": "auditor",
        "sender": "To: CA / Local Auditor",
        "time": _now_time(),
        "language": lang,
        "text": text,
        "english_translation": en,
        "voice_note_script": voice,
        "generate_voice_note": False,
        "attachment": {
            "filename": f"GSTR1_Table12_B2C_{month_label.replace(' ', '_')}.csv",
            "download_url": "/api/export-gstr1",
        },
    }