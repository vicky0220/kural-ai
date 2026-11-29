# Kural AI — Hands-Free Kirana Soundbox & WhatsApp Assistant

**Kural AI** is an always-on, Paytm-style counter soundbox and WhatsApp assistant built for Indian neighborhood kirana stores. Shopkeepers never touch an app during rush hour—Kural listens hands-free across **Tamil, Hindi, Telugu, Malayalam, Kannada, Marathi, and English**, stays silent on routine cash/UPI sales, speaks concise native confirmations only when credit or guardrails are at stake, and delivers a **9 PM native-language WhatsApp text + voice note digest** alongside **GSTR-1 Table 12 (B2C HSN Summary) CSV** exports for auditors.

## Field Research Validation (4 Kirana Stores · 2 States)
- **Store #1 (Chennai):** Verbal cross-day offsets (e.g., ₹20 curd deducted from ₹40 old-paper balance) and auditors guessing outward GST from bank statements (₹250–₹300/month).
- **Store #2 (North India):** Heavy *udhaar* (₹40k–₹50k trapped working capital); oil/*aata* hands reject Khatabook; owner writes on his palm, fears ₹130 vs. ₹140 mishearing, and confirmed ₹200–₹300/month willingness to pay.
- **Store #3 (Chennai Main Road):** High-noise cash/UPI rotation; Tamil Paytm speaker echoes and loud wholesale supplier phone calls.
- **Store #4 (North India):** Owner rejected a generic "AI app" until reframed as a **Paytm-style Soundbox**; suffers rush-hour forgetting, customer billing disputes, and reconciles once at closing time.

## Zero-Key Quickstart (Docker — One Command)
Boots cleanly with **zero API keys** into **Offline Demo Mode** using the built-in local Indian-language parser, SQLite ledger, and browser speech fallback:

```bash
docker compose up --build