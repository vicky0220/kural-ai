# Kural AI — Hands-Free Kirana Soundbox & WhatsApp Assistant

**Scaler × Wispr Flow: Build for Bharat | Round 2 · Track 04: Small Business**

Kural AI is an always-on, Paytm-style counter soundbox and WhatsApp assistant built for Indian neighborhood kirana stores. Shopkeepers never touch an app during rush hour—Kural listens hands-free across Tamil, Hindi, Telugu, Malayalam, Kannada, Marathi, and English, stays silent on routine cash/UPI sales, speaks concise native confirmations only when credit or guardrails are at stake, and delivers a 9 PM native-language WhatsApp text + voice note digest alongside GSTR-1 Table 12 (B2C HSN Summary) CSV exports for auditors.

- **Live App (Google Cloud Run):** https://kural-ai-610496103443.asia-south1.run.app/
- **Demo Video (YouTube):** https://youtu.be/PV428DCSlqw
- **Primary Field Interview Audio (Chennai & Uttarkashi):** https://drive.google.com/drive/folders/1255PlcRYAPmHqOXTI5I9T94-0mVH7pDw?usp=sharing

---

## Field Research Validation (4 Kirana Stores · 2 States)

- **Store #1 (Chennai):** Verbal cross-day offsets (e.g., ₹20 curd deducted from ₹40 old-paper balance) and auditors guessing outward GST from bank statements (₹250–₹300/month).
- **Store #2 (Uttarkashi):** Heavy udhaar (₹40k–₹50k trapped working capital); oil/aata hands reject Khatabook; owner writes on his palm, fears ₹130 vs. ₹140 mishearing, and confirmed ₹200–₹300/month willingness to pay.
- **Store #3 (Chennai Main Road):** High-noise cash/UPI rotation; Tamil Paytm speaker echoes and loud wholesale supplier phone calls.
- **Store #4 (Uttarkashi):** Owner rejected a generic "AI app" until reframed as a Paytm-style Soundbox; suffers rush-hour forgetting, customer billing disputes, and reconciles once at closing time.

---

## Zero-Key Quickstart (Docker — One Command)

Boots cleanly with zero API keys into **Offline Demo Mode** using the built-in local Indian-language parser, SQLite WAL ledger, and pre-rendered 7-language Sarvam audio clips:

```bash
docker compose up --build
```

Then open **http://localhost:8080** in your browser.

To run the 19-case automated edge-case verification suite locally:

```bash
python smoke_test.py --offline
```

---

## Environment Variables & API Keys

Kural AI runs in **Zero-Key Offline Mode** out of the box via `docker compose up`. To enable live cloud STT/TTS and Vertex AI Gemini extraction, set the following optional variables in a local `.env` file (see `.env.example`; never commit `.env`):

| Variable | Required? | Description |
| :--- | :--- | :--- |
| `SARVAM_API_KEY` | Optional (Live Voice) | API key for Sarvam AI `saaras:v4` STT and `bulbul:v4-flash` TTS across 7 Indian languages. |
| `GOOGLE_CLOUD_PROJECT` | Optional (Live LLM) | Google Cloud project ID for Vertex AI Gemini intent parsing (falls back to local parser if unset). |
| `GOOGLE_CLOUD_LOCATION` | Optional (Live LLM) | Vertex AI region (e.g., `global` or `asia-south1`). |
| `KURAL_GEMINI_MODEL` | Optional (Live LLM) | Gemini model ID (default: `gemini-3.5-flash`). |
| `TZ` | Optional | Container timezone for counter logs and ledger timestamps (default: `Asia/Kolkata`). |

---

## Team Kural AI

- **Vignesh A** — Founder | Process & Business Consultant, Infosys Consulting (B.E., MIT Chennai · MBA, IIM Raipur)
- **Anirudh MR** — Co-Founder | Business Consultant, ZS Associates (B.E., MIT Chennai)
- **Anamika Uniyal** — Co-Founder | Content Creator (B.Sc. Physics)
