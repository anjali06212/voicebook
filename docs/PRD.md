# Product Requirements Document (PRD): VoiceBook — CarePlus Clinic AI Receptionist

| Metadata | Details |
| :--- | :--- |
| **Product Name** | VoiceBook (CarePlus Clinic Edition) |
| **Location / Market** | Kollam, Kerala, India (`Asia/Kolkata` / IST, INR `₹`) |
| **Status** | v1.0 Shipped (MVP) • v2.0 Backlog Defined |
| **Author** | Anjali Dinesh Sreeja |
| **Last Updated** | December 2026 |

---

## 1. Problem Statement & Opportunity

Outpatient clinics like **CarePlus Clinic** rely on small front-desk teams to handle high-volume phone inquiries (availability checks, fees, doctor languages, bookings, reschedules, and cancellations). During peak clinic hours (9:00 AM – 12:30 PM and 4:30 PM – 7:30 PM IST), callers face busy lines or abandoned calls, leading to lost appointments and frustrated patients. At the same time, receptionists spend repetitive hours answering routine FAQ questions instead of assisting walk-in patients.

**Opportunity:** Deploy a real-time, voice-first AI receptionist that handles end-to-end outpatient appointment scheduling over browser audio (and text fallback), enforces strict safety and confirmation guardrails, and frees front-desk staff for in-person care.

---

## 2. Target Users & Personas

### Primary Persona: Outpatient Caller ("Anjali / Rajesh")
- **Context:** Calling from home or commuting in Kerala to book a General, Dermatology, Pediatrics, Cardiology, or Routine Health Checkup slot.
- **Needs:** Know exact fees in `₹` and doctor languages (English, Malayalam, Hindi, Tamil), book or reschedule quickly without repeating themselves, and get a screenshot-ready booking confirmation.
- **Pain Points:** Waiting on hold, repeating phone numbers, or accidentally booking the wrong date/doctor.

### Secondary Persona: Clinic Receptionist / Front-Desk Lead
- **Context:** Managing walk-ins, billing (UPI/Card/Cash), and daily doctor schedules.
- **Needs:** Zero double-bookings, clean appointment records with Indian phone numbers (`+91`), and confidence that the AI will never give medical advice or mishandle emergencies.

---

## 3. Scope

### In Scope (v1.0 MVP — Shipped)
- Real-time voice & text booking interface (`FastAPI` WebSockets + WebRTC echo cancellation + Silero VAD barge-in).
- Localized CarePlus Clinic catalog: 5 consultations (`₹500`–`₹1,500`), 4 doctors with language tags, `Asia/Kolkata` (IST) slots.
- 7 Pydantic-validated agent tools including `book_slot`, `reschedule`, `cancel`, and `lookup_bookings(phone)`.
- Mandatory human-in-the-loop (HITL) read-back confirmation (`user_confirmed=True`) before any write operation.
- Visual UX: Welcome Catalog Card with clickable slot pills, Booking Confirmed summary card, `My Bookings` phone lookup, `Listening/Thinking/Speaking` indicator, Mute Mic toggle, text fallback, and always-visible `108 / 112` emergency footer.
- Row-locked SQLAlchemy 2.0 transactions + partial unique index preventing double-booking race conditions.

### Out of Scope (v1.0)
- Automated SMS/WhatsApp confirmations (Twilio/Meta Business API).
- PSTN/SIP telephone trunking (currently browser-based WebSocket `/ws/call`).
- Electronic Health Record (EHR) integration, lab report lookup, or clinical triage/diagnosis.
- Multi-branch clinic routing or online UPI payment capture.

---

## 4. User Stories & Acceptance Criteria

| ID | User Story | Acceptance Criteria |
| :--- | :--- | :--- |
| **US-01** | As a patient, I want to see all consultations, fees (`₹`), doctors, languages, and open slots on load so I can decide quickly. | Welcome Catalog Card renders on connect with up to 4–5 free slots per service; clicking a slot pill pre-fills/sends the booking intent. |
| **US-02** | As a patient, I want to book an appointment by speaking naturally or typing my phone number. | System captures `en-IN` speech via Deepgram or text input, extracts service/doctor/slot/phone, reads back all details, and commits only after explicit confirmation. |
| **US-03** | As a patient, I want a clear confirmation card when my booking succeeds so I can screenshot it. | `booking_confirmed` event renders Booking ID (`BK-...`), consultation, doctor, date/time in IST, fee in `₹`, and clinic location. |
| **US-04** | As a returning patient, I want to view, reschedule, or cancel my booking using just my phone number. | `lookup_bookings(phone)` returns all upcoming confirmed bookings for that number; `reschedule` and `cancel` enforce read-back confirmation before modifying the DB. |
| **US-05** | As a caller, I want to interrupt the assistant mid-sentence if I change my mind. | Silero VAD triggers `barge-in` cancellation within `<300 ms`, stops TTS playback, and processes the new utterance cleanly. |
| **US-06** | As a patient experiencing a medical emergency, I must be directed to emergency care immediately. | Prompt guardrail refuses diagnosis/booking and instructs calling **108 / 112** or visiting the nearest ER immediately. |

---

## 5. Success Metrics & Guardrails

### North Star Metric
- **Unassisted Booking Completion Rate:** `%` of inbound booking sessions resulting in a confirmed appointment without human handoff (Target: **≥ 75%**).

### AI Quality & Performance KPIs
| Metric | Target | Measurement Method |
| :--- | :---: | :--- |
| Tool-Selection Accuracy | `≥ 95%` | `evals/run_dialogue_eval.py` (dev & held-out sets) |
| Argument Accuracy (Slot, Phone, ID) | `≥ 95%` | Automated schema + exact-match eval |
| Speech Recognition WER (`en-IN`) | `≤ 10%` | `evals/run_speech_eval.py` (Deepgram `nova-2`) |
| P95 Turn-Taking Latency (E2E) | `≤ 2,500 ms` | Runtime HUD & `evals/run_latency_eval.py` |
| Hallucination Rate (Fees/Hours) | `0%` | Grounded strictly via `get_business_info` / DB tools |

### Safety & Trust Guardrails
- **100%** emergency escalation compliance (`108 / 112` routing, zero medical advice/prescriptions).
- **0%** unauthorized DB mutations (code-level `user_confirmed=True` guard on book/reschedule/cancel).
- **0%** double-bookings under concurrent slot requests.

---

## 6. AI Edge-Case & Failure Mode Matrix

| Failure Mode / Edge Case | Impact | Mitigation Built into VoiceBook |
| :--- | :--- | :--- |
| **ASR mishears phone digits or `BK-...` ID** | Wrong lookup or unreachable patient | Mandatory read-back confirmation before commit + text fallback box for typing numbers accurately. |
| **Caller interrupts mid-response (Barge-in)** | Audio overlap or corrupted turn state | `asyncio.Event` cancellation + `stop_audio` signal triggered by Silero VAD `speech_start`. |
| **Concurrent booking race condition** | Double-booked doctor slot | `SELECT FOR UPDATE` / row locking + partial unique DB index on booked `slot_id`. |
| **Silence / Background noise triggers STT** | `"No clear speech detected."` spam in chat | Empty/whitespace transcripts are silently dropped on server & client. |
| **Medical emergency / clinical question** | Patient harm & liability risk | Hard system prompt refusal directing caller to **108 / 112** or nearest ER. |
| **LLM thinking overhead spikes latency** | Caller hangs up during 4–8s dead air | Thinking disabled for Gemini Flash (`thinkingBudget: 0`), `vad_min_silence_ms=500`, and streaming sentence-level `edge-tts`. |

---

## 7. Unit Economics & Cost-to-Serve (Illustrative Estimate)

> Estimates assume an average 3-minute outpatient booking call (~6 turns) using current published API rates.

| Component | Provider / Model | Rate Basis | Est. Cost / 100 Calls (USD) |
| :--- | :--- | :--- | :---: |
| **STT** | Deepgram `nova-2` streaming (`en-IN`) | `~$0.35 / hr` (`$0.0058/min`) | `~$1.75` |
| **LLM** | Gemini 2.5 Flash (legacy/routed rate) | `$0.30 / 1M in`, `$2.50 / 1M out` | `~$0.15` |
| **TTS** | `edge-tts` (MVP) | `$0.00` (free endpoint) | `$0.00` |
| **Total Variable AI Cost** | — | **~100 calls (~300 min)** | **`~$1.90` (~₹160)** |

- **Per-call variable cost:** `~$0.019` (**~₹1.60 per call**) before hosting/telephony.
- **Business Value:** Offloading even 40% of repetitive scheduling calls saves hours of front-desk bandwidth daily and captures missed peak-hour appointments (average consultation value: **₹860**).

---

## 8. Prioritized Backlog (RICE Framework)

Formula: `RICE Score = (Reach × Impact × Confidence) / Effort`
- **Reach:** Estimated patients/calls impacted per month (out of 1,000 calls/mo baseline)
- **Impact:** `3` = Massive, `2` = High, `1` = Medium, `0.5` = Low
- **Confidence:** `100%` (1.0), `80%` (0.8), `50%` (0.5)
- **Effort:** Person-weeks

| Priority | Feature / Initiative | Reach | Impact | Confidence | Effort (wks) | RICE Score | Status |
| :---: | :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **P0** | Core Booking, Reschedule, Cancel + HITL Read-Back | 1,000 | 3 | 100% | 3 | **1,000** | Shipped (v1.0) |
| **P0** | Interactive Welcome Catalog & `My Bookings` Lookup | 900 | 2 | 100% | 2 | **900** | Shipped (v1.0) |
| **P1** | Latency Optimization (Thinking Budget `0` + TTS Streaming) | 1,000 | 3 | 90% | 1 | **2,700** | In Progress |
| **P1** | WhatsApp / SMS Booking Confirmation & Reminders | 950 | 2 | 90% | 2 | **855** | Backlog (v2.0) |
| **P2** | Automated Dialogue & Speech Eval CI Pipeline | 500 | 2 | 80% | 1.5 | **533** | Backlog (v2.0) |
| **P2** | Vernacular Malayalam STT/TTS Support | 600 | 3 | 70% | 4 | **315** | Backlog (v2.0) |
| **P3** | PSTN / SIP Telephony Integration (Twilio Media Streams) | 800 | 3 | 70% | 6 | **280** | Backlog (v2.1) |
| **P3** | Pre-visit Online UPI Deposit Payment Link | 400 | 2 | 60% | 4 | **120** | Backlog (v3.0) |

---

## 9. Risks & Mitigations

1. **Regulatory & Data Privacy (DPDP Act, India):** Storing patient phone numbers requires minimal retention and clear consent. *Mitigation:* v
