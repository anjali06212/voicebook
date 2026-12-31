# Product Requirements Document (PRD): VoiceBook — CarePlus Clinic AI Receptionist

| Metadata | Details |
|---|---|
| Product Name | VoiceBook (CarePlus Clinic Edition) |
| Location / Market | Kollam, Kerala, India (Asia/Kolkata / IST, INR ₹) |
| Status | v1.0 MVP built and tested locally (not deployed, no real users yet) • v2.0 backlog defined |
| Author | Anjali D S |
| Last Updated | December 2026 |

## 1. Problem Statement & Opportunity
Outpatient clinics like CarePlus Clinic rely on small front-desk teams to handle high-volume phone inquiries (availability checks, fees, doctor languages, bookings, reschedules, and cancellations). During peak hours (9:00 AM – 12:30 PM and 4:30 PM – 7:30 PM IST), callers may face busy lines or abandoned calls, which can lead to lost appointments and frustrated patients. At the same time, receptionists spend repetitive hours answering routine questions instead of assisting walk-in patients.

**Opportunity:** a real-time, voice-first AI receptionist that handles outpatient appointment scheduling over browser audio (with text fallback), enforces strict safety and confirmation guardrails, and frees front-desk staff for in-person care.

*Note: CarePlus Clinic is a fictional clinic and all data is synthetic. The problem above is based on assumptions about clinic workflows, not on interviews (see Section 10).*

## 2. Target Users & Personas
**Primary persona: Outpatient caller ("Meera")**
- Context: calling from home or while commuting in Kerala to book a General, Dermatology, Pediatrics, Cardiology, or Routine Health Checkup slot.
- Needs: know exact fees in ₹ and doctor languages (English, Malayalam, Hindi, Tamil), book or reschedule quickly without repeating herself, and get a booking confirmation she can screenshot.
- Pain points: waiting on hold, repeating phone numbers, or accidentally booking the wrong date or doctor.

**Secondary persona: Clinic receptionist / front-desk lead**
- Context: managing walk-ins, billing (UPI/Card/Cash), and daily doctor schedules.
- Needs: zero double-bookings, clean appointment records with Indian phone numbers (+91), and confidence that the AI will never give medical advice or mishandle emergencies.

## 3. Scope
**In scope (v1.0 MVP, built)**
- Real-time voice and text booking interface (FastAPI WebSockets, browser echo cancellation, Silero VAD with barge-in).
- Localised CarePlus catalog: 5 consultations (₹500–₹1,500), 4 doctors with language tags, Asia/Kolkata (IST) slots.
- 6 Pydantic-validated agent tools: check_slots, book_slot, reschedule, cancel, lookup_bookings(phone), get_business_info.
- Mandatory human-in-the-loop read-back confirmation (user_confirmed=True) before any write operation, enforced in code.
- Visual UX: welcome catalog card with clickable slot pills, booking-confirmed summary card, "My Bookings" phone lookup, Listening/Thinking/Speaking indicator, mute toggle, text fallback, and an always-visible 108 / 112 emergency footer.
- Row-locked SQLAlchemy 2.0 transactions and a partial unique index to prevent double-booking.

**Out of scope (v1.0)**
- Automated SMS/WhatsApp confirmations (Twilio / Meta Business API).
- PSTN/SIP telephone trunking (currently browser-based WebSocket /ws/call).
- EHR integration, lab report lookup, or clinical triage/diagnosis.
- Multi-branch clinic routing or online UPI payment capture.

## 4. User Stories & Acceptance Criteria
| ID | User story | Acceptance criteria |
|---|---|---|
| US-01 | As a patient, I want to see all consultations, fees (₹), doctors, languages, and open slots on load so I can decide quickly. | Welcome catalog card renders on connect with up to 4–5 free slots per service; clicking a slot pill sends the booking intent. |
| US-02 | As a patient, I want to book an appointment by speaking naturally or typing my phone number. | System captures en-IN speech via Deepgram or text input, extracts service/doctor/slot/phone, reads back all details, and commits only after explicit confirmation. |
| US-03 | As a patient, I want a clear confirmation card when my booking succeeds so I can screenshot it. | A booking_confirmed event renders Booking ID (BK-...), consultation, doctor, date/time in IST, fee in ₹, and clinic location. |
| US-04 | As a returning patient, I want to view, reschedule, or cancel my booking using just my phone number. | lookup_bookings(phone) returns all upcoming confirmed bookings for that number; reschedule and cancel enforce read-back confirmation before modifying the database. |
| US-05 | As a caller, I want to interrupt the assistant mid-sentence if I change my mind. | Silero VAD triggers barge-in cancellation, stops TTS playback, and processes the new utterance. Target: under 300 ms (not yet measured). |
| US-06 | As a patient in a medical emergency, I must be directed to emergency care immediately. | The prompt guardrail refuses diagnosis and booking and instructs the caller to dial 108 / 112 or go to the nearest ER. |

## 5. Success Metrics & Guardrails
*All figures below are **targets**. The evaluation scripts and datasets are written, but they have not been run yet, so there are no measured results.*

**North star metric**
- Unassisted booking completion rate: % of inbound booking sessions that end in a confirmed appointment without human handoff. Target: ≥ 75%.

**AI quality and performance targets**
| Metric | Target | Measurement method |
|---|---|---|
| Tool-selection accuracy | ≥ 95% | evals/run_dialogue_eval.py (dev and held-out sets) |
| Argument accuracy (slot, phone, ID) | ≥ 95% | Automated schema and exact-match eval |
| Speech recognition WER (en-IN) | ≤ 10% | evals/run_speech_eval.py (Deepgram nova-2) |
| P95 turn-taking latency (end to end) | ≤ 2,500 ms | Runtime HUD and evals/run_latency_eval.py |
| Hallucination rate (fees/hours) | 0% | Answers grounded in get_business_info and database tools |

**Safety and trust guardrails (design requirements)**
- 100% emergency escalation compliance (108 / 112 routing, no medical advice or prescriptions).
- 0 unauthorised database changes (code-level user_confirmed=True guard on book, reschedule and cancel).
- 0 double-bookings under concurrent slot requests.

## 6. AI Edge-Case & Failure Mode Matrix
| Failure mode / edge case | Impact | Mitigation built into VoiceBook |
|---|---|---|
| ASR mishears phone digits or BK-... ID | Wrong lookup or unreachable patient | Mandatory read-back confirmation before commit, plus a text fallback box for typing numbers accurately. |
| Caller interrupts mid-response (barge-in) | Audio overlap or corrupted turn state | asyncio.Event cancellation and a stop_audio signal triggered by Silero VAD speech start. |
| Concurrent booking race condition | Double-booked doctor slot | Row locking (SELECT ... FOR UPDATE) and a partial unique database index on the booked slot. Row locks apply on PostgreSQL; on SQLite the unique index is the safeguard. |
| Silence or background noise triggers STT | Empty "no clear speech" messages in chat | Empty or whitespace transcripts are dropped on the server and client. |
| Medical emergency or clinical question | Patient harm and liability risk | System-prompt refusal directing the caller to 108 / 112 or the nearest ER. |
| LLM thinking overhead spikes latency | Caller hangs up during dead air | Thinking disabled for Gemini Flash, 500 ms end-of-speech silence, and sentence-level TTS streaming. |

## 7. Unit Economics & Cost-to-Serve (Illustrative Estimate)
*Assumes an average 3-minute booking call (about 6 turns). Rates are from published pricing at the time of writing and should be re-checked before relying on them. This is an estimate, not a measured cost.*

| Component | Provider / model | Rate basis | Est. cost per 100 calls (USD) |
|---|---|---|---|
| STT | Deepgram nova-2 streaming (en-IN) | about $0.0058 / min | about $1.75 |
| LLM | Gemini 2.5 Flash | $0.30 / 1M input, $2.50 / 1M output tokens | about $0.15 |
| TTS | edge-tts (MVP) | free endpoint | $0.00 |
| **Total variable AI cost** | | about 300 minutes | **about $1.90 (about ₹160)** |

Per-call variable cost: about $0.019 (about ₹1.60), before hosting and telephony.

**Business value (hypothetical):** if even 40% of repetitive scheduling calls were handled automatically, front-desk time would be freed and some missed peak-hour appointments recovered. The ₹860 average consultation value is the mean of this catalog's fees, not clinic data.

## 8. Prioritised Backlog (RICE Framework)
Formula: RICE = (Reach × Impact × Confidence) / Effort

- **Reach:** patients/calls affected per month, out of an **assumed baseline of 1,000 calls per month** (illustrative, not real data).
- **Impact:** 3 = massive, 2 = high, 1 = medium, 0.5 = low.
- **Confidence:** 100% = 1.0, 80% = 0.8, 50% = 0.5.
- **Effort:** person-weeks (estimates).
- **Priority:** P0 = must exist for launch; P1 = next release; P2/P3 = later.

| Priority | Feature / initiative | Reach | Impact | Confidence | Effort (wks) | RICE | Status |
|---|---|---|---|---|---|---|---|
| P0 | Latency optimisation (thinking budget 0 and TTS streaming) | 1,000 | 3 | 90% | 1 | 2,700 | Built; measurement pending |
| P0 | Core booking, reschedule, cancel with read-back confirmation | 1,000 | 3 | 100% | 3 | 1,000 | Built (v1.0) |
| P0 | Interactive welcome catalog and My Bookings lookup | 900 | 2 | 100% | 2 | 900 | Built (v1.0) |
| P1 | WhatsApp / SMS booking confirmation and reminders | 950 | 2 | 90% | 2 | 855 | Backlog (v2.0) |
| P2 | Automated dialogue and speech eval CI pipeline | 500 | 2 | 80% | 1.5 | 533 | Backlog (v2.0) |
| P2 | Vernacular Malayalam STT/TTS support | 600 | 3 | 70% | 4 | 315 | Backlog (v2.0) |
| P3 | PSTN / SIP telephony integration (Twilio Media Streams) | 800 | 3 | 70% | 6 | 280 | Backlog (v2.1) |
| P3 | Pre-visit online UPI deposit payment link | 400 | 2 | 60% | 4 | 120 | Backlog (v3.0) |

## 9. Risks & Mitigations
| Risk | Why it matters | Mitigation / next step |
|---|---|---|
| **Data privacy (DPDP Act, India)** | Storing patient names and phone numbers requires minimal retention and clear consent. | Collect only what a booking needs, store no raw audio by default, use synthetic data in the MVP, and add a consent line and a retention policy before any real deployment. |
| **Phone-number-only lookup** | Anyone who knows a number could view or change that person's bookings. | Acceptable for a demo with synthetic data. For real use, add a verification step such as an OTP to the registered number. |
| **Wrong action from misheard speech** | A booking, reschedule or cancellation could target the wrong person or slot. | Read-back confirmation enforced in code, text fallback, and clarifying questions for vague dates. |
| **Unsafe or incorrect LLM answers** | A medical or policy answer that is wrong could harm a patient. | Strict prompt scope (6 tools only), answers grounded in tools and database, and emergency redirection to 108 / 112. |
| **Latency and dead air** | Slow replies make callers hang up. | Thinking disabled, streamed TTS, and a latency eval to measure P95 before launch. |
| **Vendor dependence** | The free edge-tts endpoint is unofficial and may change or be rate-limited. STT/LLM prices and availability may change. | Keep a local fallback (faster-whisper, Piper), keep the LLM layer swappable through LiteLLM, and re-check costs. |
| **Unproven quality** | Eval datasets exist, but no results do, so accuracy and latency targets are unverified. | Run the dialogue, speech and latency evals, record the results here, and revise the targets. |

## 10. Open Questions & Needs User Validation
- Have not yet interviewed patients or receptionists. Assumptions about peak hours, call volume and pain points need validating with real clinic staff.
- Is voice in the browser acceptable, or do patients expect a phone number to call?
- Do callers prefer to confirm by voice, or by tapping a confirmation card?
- How well does en-IN speech recognition handle Malayalam-accented English and Malayalam code-switching?
- What does a clinic actually spend per call today, and what share of calls are bookings?
- **Next steps:** run the three evals, interview 5–8 people who book clinic appointments, and update the metrics and backlog with what I learn.
