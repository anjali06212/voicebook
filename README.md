# VoiceBook — CarePlus Clinic AI Receptionist

📄 **[Read the AI Product Requirements Document (PRD) →](docs/PRD.md)**

VoiceBook is a real-time, phone-style voice and text AI receptionist built for **CarePlus Clinic** (Kollam, Kerala). It combines WebRTC echo-cancelled browser microphone capture, CPU-friendly Silero VAD with instant barge-in cancellation, persistent-connection Deepgram (`en-IN`) / local Faster-Whisper STT, LiteLLM tool-calling (`gemini/gemini-2.5-flash` with thinking disabled for low TTFT), first-clause streaming Edge-TTS / Piper synthesis, and async SQLAlchemy 2.0 + Alembic booking persistence.

> **Safety & Synthetic Data Notice:** VoiceBook uses synthetic doctor, schedule, and booking data (`app/db/seed.py`, `app/data/faq.json`), stores no raw audio by default, does not provide medical diagnoses or prescriptions, and instructs callers with emergency symptoms to call **108 / 112** or visit the nearest emergency room immediately.

---

## Features

- **Interactive Welcome Catalog Card:** On WebSocket connect (and via `GET /api/catalog`), displays available consultations, INR (`₹`) fees, assigned doctors, spoken languages, clickable upcoming free IST slot pills, and clinic payment/reschedule policies without reading the entire card aloud.
- **Visual Booking Confirmation Card:** Emits a structured `booking_confirmed` card with Booking ID, consultation, doctor, date/time (IST), fee (`₹`), patient details, and clinic location whenever a booking succeeds.
- **"My Bookings" Phone Lookup:** Callers can search upcoming confirmed appointments by Indian phone number (`GET /api/bookings` and `lookup_bookings(phone)`) and trigger quick Reschedule or Cancel requests without memorizing a `BK-...` ID.
- **Live Voice State Indicator & Call Controls:** Displays real-time `Listening...`, `Thinking...`, and `Speaking...` status pills alongside **Start Call**, **Mute Mic**, **End Call**, and a **text fallback input** for noisy rooms or phone numbers.
- **Clean Patient Transcript:** Keeps tool-call diagnostics in server-side structured JSON logs rather than cluttering the chat UI, and silently ignores empty/whitespace STT outputs.
- **Strict HITL Read-Back Confirmations:** Code-level guards (`user_confirmed=True`) require explicit caller confirmation after read-back before committing `book_slot`, `reschedule`, or `cancel`, backed by DB-level uniqueness constraints to prevent double-booking races.
- **Emergency & Medical Safety Guardrails:** System prompt, FAQ data, and a persistent UI footer direct medical emergencies to **108 / 112** or the nearest ER.

---

## Consultations & Pricing (INR / IST)

Clinic Hours: **Monday – Saturday, 9:00 AM – 8:00 PM IST** (Closed Sundays) • Location: **Kollam, Kerala** • Payments: **UPI, Card, and Cash** at reception • Free reschedule/cancel up to 2 hours before appointment.

| Consultation | Duration | Fee (INR) | Doctor | Languages Spoken |
| :--- | :---: | :---: | :--- | :--- |
| General Consultation | 20 min | `₹500` | Dr. Arun Nair | English, Malayalam, Hindi |
| Dermatology Consultation | 30 min | `₹700` | Dr. Meera Menon | English, Malayalam |
| Pediatrics Consultation | 20 min | `₹600` | Dr. Kavya Verma | English, Malayalam, Hindi |
| Cardiology Consultation | 30 min | `₹1,000` | Dr. Rajesh Iyer | English, Hindi, Tamil |
| Routine Health Checkup | 45 min | `₹1,500` | Dr. Arun Nair | English, Malayalam, Hindi |

---

## Tech Stack

- **Backend & Real-Time Transport:** FastAPI, Uvicorn, WebSockets (`/ws/call`), REST (`/healthz`, `/api/catalog`, `/api/bookings`)
- **Voice Activity Detection & Barge-In:** Silero VAD (`silero-vad`, 16kHz PCM16, 500ms default end-of-speech silence) + `asyncio.Event` cancellation
- **Speech-to-Text (STT):** Deepgram `nova-2` (`language=en-IN`, raw `linear16` PCM16 over a persistent `httpx.AsyncClient`) or local CPU `faster-whisper` (`int8`)
- **LLM & Dialogue:** LiteLLM (`gemini/gemini-2.5-flash` with `reasoning_effort="none"` to eliminate thinking latency; secondary `openai/gpt-4o-mini`) with Pydantic-validated tool calling
- **Text-to-Speech (TTS):** Streaming `edge-tts` (first-clause comma/sentence chunking + shared `aiohttp.TCPConnector`) or local `piper`
- **Database & Migrations:** SQLAlchemy 2.0 (async SQLite via `aiosqlite` for local dev / PostgreSQL via `asyncpg`), Alembic
- **Observability:** Structured JSON logging (`call_id`, `turn_id` contextvars) + optional Langfuse tracing

---

## Architecture

```mermaid
flowchart LR
    Browser["Browser Mic & UI Client<br/>(WebRTC AEC + 16kHz PCM + Cards)"] <-->|WebSocket /ws/call| WS["FastAPI Server"]
    WS -->|16kHz PCM frames| VAD["Silero VAD Segmenter"]
    VAD -->|speech_start: barge-in| Cancel["asyncio.Event + stop_audio"]
    VAD -->|speech_end audio| STT["STT Provider<br/>(Deepgram en-IN / faster-whisper)"]
    STT -->|transcript| LLM["DialogueManager (LiteLLM)<br/>Gemini 2.5 Flash (reasoning_effort=none)"]
    LLM <-->|Pydantic-validated 6 tools| Tools["Clinic Tools"]
    Tools <-->|Unique Partial Index + Lock| DB["SQLite / PostgreSQL<br/>(SQLAlchemy 2.0 + Alembic)"]
    Tools -->|FAQ lookup| FAQ["app/data/faq.json"]
    LLM -->|First-clause SentenceChunker| TTS["TTS Provider<br/>(Edge-TTS / Piper)"]
    TTS -->|MP3/WAV frames| WS
    WS -->|Metrics & spans| Obs["Structured JSON Logs + Langfuse"]
```

---

## Project Structure

```text
voicebook/
├── app/
│   ├── main.py              # FastAPI app, /healthz, /api/catalog, /api/bookings, /ws/call
│   ├── config.py            # Pydantic Settings loaded from .env
│   ├── logging_setup.py     # Structured JSON logger with call_id/turn_id contextvars
│   ├── observability.py     # Langfuse wrapper (graceful no-op if keys omitted)
│   ├── db/
│   │   ├── models.py        # Staff, Service, Slot, Booking (partial unique index on confirmed slots)
│   │   ├── session.py       # Async SQLAlchemy engine & session management
│   │   └── seed.py          # Idempotent CarePlus Clinic seed data + BK-1001 sample booking
│   ├── agent/
│   │   ├── tools.py         # Pydantic schemas + 6 clinic tools + welcome catalog helper
│   │   ├── prompts.py       # IST-anchored CarePlus Clinic prompt (HITL + medical safety rules)
│   │   ├── dialogue.py      # LiteLLM streaming & tool-calling loop
│   │   └── streaming.py     # First-clause SentenceChunker + TTS streaming & barge-in
│   ├── voice/
│   │   ├── vad.py           # Silero VAD wrapper & stateful VADSegmenter
│   │   ├── stt.py           # Persistent-client DeepgramSTT (en-IN) & FasterWhisperSTT
│   │   └── tts.py           # Shared-connector EdgeTTS & PiperTTS
│   └── data/
│       └── faq.json         # CarePlus Clinic FAQ (hours, Kollam address, INR fees, emergency)
├── static/
│   ├── index.html           # CarePlus Clinic receptionist UI & safety footer
│   └── app.js               # 16kHz PCM capture, cards (catalog/booking/lookup), voice state, barge-in
├── alembic/                 # Alembic configuration & initial schema migration
├── evals/                   # Dev/heldout/robustness datasets + dialogue, speech, latency, cost evals
├── tests/                   # API/WebSocket, dialogue/chunker, Deepgram STT, and DB tool tests
├── .github/workflows/ci.yml # Ruff lint + pytest CI
├── Dockerfile
├── docker-compose.yml
├── pyproject.toml
└── requirements.txt
```

---

## Local Setup & Run

### 1. Create Virtual Environment & Install Dependencies
```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
```
Edit `.env` and set your API keys (e.g., `GEMINI_API_KEY=...`, and optionally `DEEPGRAM_API_KEY=...` with `STT_PROVIDER=deepgram`).

### 2. Run Migrations & Seed CarePlus Clinic Data
```powershell
alembic upgrade head
python -m app.db.seed
```

### 3. Start the Server
```powershell
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```
Open `http://localhost:8000` in Chrome or Edge, click **Start Call**, view the consultation & free slot cards, and speak or type in the message bar. You can also test **My Bookings** with `+91 98765 43210` (`BK-1001`).

---

## Tests & Linting

```powershell
.venv\Scripts\ruff.exe check app tests evals
.venv\Scripts\python.exe -m pytest -v
```

### Evaluation Scripts (Optional, Requires Live API Keys)
```powershell
python evals/run_dialogue_eval.py --dataset evals/dialogues_dev.jsonl
python evals/run_dialogue_eval.py --dataset evals/dialogues_heldout.jsonl
python evals/run_latency_eval.py --turns 50
```

---

## Disclaimer

VoiceBook is a demonstration AI appointment receptionist using synthetic clinic data. It does **not** provide medical advice, diagnoses, or prescriptions. For any medical emergency, call **108 / 112** or visit the nearest emergency room immediately.
