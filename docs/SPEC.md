# Voice Agent: Build Specification

Agentic Multilingual Banking Voice Assistant | AUreka Multilingual Inbound Voice Agent Challenge | Version 0.1
Working name: Voice Agent (package names use `voice_agent`). Tagline: Listen. Understand. Act.

## 0. How to use this document
1. Save this file as `docs/SPEC.md`. Put the challenge PDF, the Excel data and the knowledge base files under `data/raw/`. Commit only synthetic or approved data.
2. Follow the workspace rules in section 18.1.
3. Build in phases (M0 through M6), finishing each phase with tests run and a short walkthrough.

## 1. Product summary
Voice Agent is an agentic conversational system operating inside controlled banking workflows. A caller speaks English, Hindi or Hinglish. The system transcribes, understands, answers from an approved knowledge base, reads customer data and performs permitted actions through a simulated (mock) bank. The language model proposes; deterministic backend code decides and executes. It is not a fully autonomous banking agent.

### 1.1 Non-negotiable rules (the control contract)
1. The LLM never sees or produces customer identifiers or full account or card numbers. It uses opaque refs (`acct_1`, `card_1`) and last-4 digits. The gateway injects the real customer from the session.
2. A write runs only after: authenticated session, ownership check, policy check, a single-use confirmation token bound to the exact action, and an idempotency key. Each step is audited.
3. Success is spoken only after the mock bank API returns success. Failure is reported as failure.
4. Only masked identifiers (last 4 digits) are spoken or displayed.
5. PIN, password, CVV and OTP never pass through STT, the LLM, logs or the database. The OTP is typed on a secure on-screen keypad that posts straight to the REST API. Digit runs in transcripts are redacted before storage and before the LLM.
6. Knowledge answers come only from retrieved approved passages and the structured rates table. If nothing relevant is retrieved, say so and offer a human. Never invent rates, charges or eligibility.
7. The bank is simulated. The UI shows a permanent `SIMULATED INTEGRATION` banner and the agent says so at call start.
8. Use only the provided synthetic data and approved knowledge base.
9. TTS uses a standard synthetic voice that does not imitate a specific person.
10. Every call produces one audit record: timestamps, intent, confirmations, system calls, outcomes, errors, escalations.
11. Ask for clarification instead of guessing when account, card, action or amount is uncertain.
12. Every call ends with an answer, a completed request or a transfer.

## 2. Scope
MVP (must work end to end):
- Journeys J1 general information, J2 personalised information, J3 controlled action, J4 human transfer.
- Read tools: savings balances, FD, loans and EMI, credit card (read only), last transactions, relationship summary.
- Write tools: debit card block (temporary or permanent), ECOM, POS and ATM enable or disable.
- English, Hindi, Hinglish; voice with a text-mode fallback; barge-in.
- Audit record per call; back-office panel showing tool calls and audit trail; benchmark report.

Stretch: analytics dashboard (unresolved needs, high-friction journeys), frustration-triggered escalation, more Indian languages through the chosen provider.
Out of scope: real telephony (SIP), real core banking, voice biometrics, payments or transfers, credit card blocking.

## 3. Technology stack
Every external provider sits behind an interface with a Fake implementation for tests and offline demos.
- Backend: Python 3.12+, FastAPI, uvicorn, asyncio, Pydantic v2
- DB: PostgreSQL 16 + pgvector, SQLAlchemy 2 async, Alembic
- Tool protocol: Official Python MCP SDK (FastMCP) — `bank-mcp`, `knowledge-mcp`, `handoff-mcp`
- LLM: `LLMProvider` with tool calling (Gemini via `google-genai`; alternatives Claude or OpenAI)
- STT: `STTProvider`, streaming, hi/en/code-mixed (Sarvam, Deepgram, Google Cloud STT; Whisper batch for sample-recording tests)
- TTS: `TTSProvider`, standard voice (Sarvam, Google Cloud TTS, Azure, ElevenLabs)
- VAD: Silero VAD on server; energy gate on client for barge-in
- Embeddings: Multilingual embedding model via `EmbeddingProvider`
- Frontend: React 18, Vite, TypeScript, plain CSS (white background, no decoration)
- Ops: Docker Compose, structlog JSON logs

Text-mode fallback: if audio or a provider fails, the user can type and the agent replies in text (and speech if TTS works).

## 4. Architecture
```
Browser (React) --WSS audio + events--> Voice Gateway (FastAPI WebSocket)
   |                                      |-> VAD / endpointing -> STTProvider
   |                                      |-> Orchestrator -> LLMProvider
   |                                      |      |-> Policy Gateway -> MCP servers (bank, knowledge, handoff)
   |                                      |      |-> Session state + Audit (Postgres)
   |                                      |-> TTSProvider -> audio chunks back
   +--REST (OTP keypad, analytics, back-office)--> API (FastAPI) -> Postgres + pgvector
```

Turn lifecycle:
1. Client streams 16 kHz PCM16 frames over the WebSocket.
2. Server VAD and STT endpoint the utterance; partial transcripts go to the UI.
3. Redaction strips digit runs that look like PIN, CVV, OTP or card numbers.
4. Orchestrator loads session state and the transcript with language tag.
5. LLM returns either a spoken answer or a tool call (intent, arguments by opaque refs).
6. Policy Gateway validates the call (section 8), injects identity, calls the MCP tool.
7. Structured result returns to the LLM, which writes a short spoken reply.
8. Reply is checked (no unmasked numbers, no unconfirmed success claims), then sent to TTS.
9. Audio streams to the client; barge-in cancels it.
10. Turn, tool calls and state changes are written to the audit tables.

## 5. Repository structure
```
voice-agent/
  docs/SPEC.md
  data/raw/            # provided Excel, PDFs, sample recordings (synthetic only)
  data/kb/             # parsed knowledge base chunks + rates.json
  backend/
    app/main.py        # FastAPI app, routers
    app/voice/         # ws handler, vad, turn manager, providers (stt, tts)
    app/agent/         # orchestrator, state machine, prompts, intent schemas, redaction
    app/policy/        # gateway, tool registry, confirmation, idempotency, masking
    app/mcp_servers/   # bank_mcp.py, knowledge_mcp.py, handoff_mcp.py
    app/bank/          # mock bank service, repositories, import script
    app/kb/            # ingestion, retriever, rates lookup
    app/audit/         # audit writer, event types, analytics views
    app/api/           # REST routers (sessions, auth, customers, cards, handoffs, analytics)
    app/db/            # models, alembic migrations
    tests/             # unit, contract, scenario, security
  frontend/            # call console, back-office panel, agent desk, analytics
  bench/               # cases.yaml, run_bench.py, reports/
  docker-compose.yml
  .env.example
```

## 6. Voice pipeline and WebSocket protocol
Audio: AudioWorklet captures mono, resamples to 16 kHz PCM16, sends 20 ms binary frames (640 bytes). TTS audio returns as binary PCM16 with the sample rate announced in `tts.start`.
Client -> server events (JSON text frames): `session.start {lang_pref: en|hi|hinglish|auto}`, `barge_in {turn_id, played_ms}`, `text.input {text}` (fallback), `session.end`.
Server -> client events: `session.ready {session_id, disclosure}`, `transcript.partial {text}`, `transcript.final {text, lang, confidence}`, `agent.text {turn_id, text}`, `tts.start {turn_id, sample_rate}`, `tts.end {turn_id}`, `state.update {workflow_state, auth_state}`, `secure_input.request {kind: otp}`, `tool.event {name, status}` (back-office panel only), `handoff.created {ref, department}`, `error {code, message}`.

Turn taking:
- Endpointing: speech end after about 600 ms silence (tunable) or the STT provider endpoint. Minimum speech 200 ms.
- Mid-sentence corrections: the latest value wins; state manager overwrites entity slots.
- Barge-in: client energy VAD detects speech above 150 ms during playback, stops audio at once and sends `barge_in` with `played_ms`. Server cancels TTS and LLM tasks, trims the assistant message in history to what was played, and starts a new user utterance.
- Language: ask or auto-detect at start; per-turn language ID from STT; reply in the caller language; allow switching mid-call.

Latency budget: endpoint ~600 ms, STT final <300 ms after endpoint, LLM first token <700 ms, TTS first audio <300 ms, time to first audio ~2 s or better.

## 7. Dialogue management
Intents: `GENERAL_INFO`, `PRODUCT_RECOMMENDATION`, `BALANCE`, `FD_DETAILS`, `LOAN_EMI`, `CREDIT_CARD_DETAILS`, `TRANSACTIONS`, `RELATIONSHIP_SUMMARY`, `DEBIT_CARD_STATUS`, `BLOCK_DEBIT_CARD`, `CHANNEL_CONTROL`, `HUMAN_HELP`, `SMALLTALK`, `OUT_OF_SCOPE`.
Entities: `account_ref`, `card_ref`, `channel` (`ecom|pos|atm`), `enable_or_disable`, `block_mode` (`temporary|permanent`), `loan_ref`, `time_range`, `product_type`.
Workflow state machine (sensitive actions): `REQUESTED -> IDENTIFIED -> AUTHENTICATED -> AUTHORIZED -> AWAITING_CONFIRMATION -> EXECUTED`. Terminal alternatives: `REJECTED`, `FAILED`, `CANCELLED`, `ESCALATED`. Implemented in `app/agent/state.py` as an explicit transition table.

## 8. Tool layer: MCP servers behind a policy gateway
Tools:
- `search_banking_knowledge` (public)
- `get_rate` (public)
- `get_customer_profile` (personal read)
- `get_accounts` (personal read)
- `get_fd_details` (personal read)
- `get_loan_details` (personal read)
- `get_credit_card` (personal read)
- `get_recent_transactions` (personal read)
- `get_debit_card_status` (personal read)
- `block_debit_card` (sensitive write)
- `update_channel_control` (sensitive write)
- `create_human_handoff` (escalation)

Confirmation token: HMAC-SHA256 over `session_id`, `tool`, canonical `args`, `card_ref` and `expiry`; single use; TTL 120 s; stored in `confirmations`.

## 9. Authentication, authorisation and data protection
Simulated authentication flow:
1. Caller states registered mobile number (or types it). Gateway matches it to `customers.mobile`. Numbers are masked in logs.
2. Server issues a mock OTP and shows it in a clearly labelled simulated SMS panel in the UI.
3. Server sends `secure_input.request {kind: otp}`; the UI shows a keypad; digits post directly to `POST /api/v1/sessions/{id}/auth/verify` over REST.
4. Three failures lock the session for the call and offer a human. Session auth expires after 10 minutes of inactivity.

## 10. Knowledge base (RAG)
Sources: CASA + TD KB, Assets (loans) KB, MF, HI, LI and 3-in-1 KB, Rates at a Glance (effective 23 April 2026).
Account to debit card mapping:
- BSBDA and Vikaas -> RuPay Classic
- Digital -> RuPay Platinum
- Value -> Visa Gold
- Platinum -> Platinum Debit Card
- Royale -> Royale Debit Card

## 11. Data model and mock bank import
Tables: `customers`, `accounts`, `transactions`, `deposits`, `loans`, `debit_cards`, `credit_cards`, `sessions`, `turns`, `tool_calls`, `confirmations`, `audit_events`, `handoffs`, `kb_documents`, `kb_chunks`.
Import (`app/bank/import_data.py`): read the Excel with openpyxl or pandas; read the Data Dictionary sheet first and map columns from it. Validate after load: 100 customers, 1,742 transactions, every transaction maps to an account, every debit card maps to its account type per the mapping above.

## 12. REST API (proposed contracts)
Envelope: `{data, error, correlation_id}`. Headers: `X-Correlation-ID`, `Idempotency-Key` (state-changing calls).
Endpoints: `POST /api/v1/sessions`, `WS /api/v1/sessions/{id}/audio`, `POST /api/v1/sessions/{id}/auth/start`, `POST /api/v1/sessions/{id}/auth/verify`, `GET /api/v1/customers/{id}/profile`, `GET /api/v1/customers/{id}/transactions`, `GET /api/v1/customers/{id}/loans`, `POST /api/v1/cards/{ref}/block`, `PATCH /api/v1/customers/{id}/channels/{channel}`, `POST /api/v1/handoffs`, `GET /api/v1/handoffs`, `GET /api/v1/audit/sessions/{id}`, `GET /api/v1/analytics/summary`.

## 13. Escalation, audit and analytics
Audit event types: `CALL_STARTED`, `LANGUAGE_SET`, `TRANSCRIPT_FINAL`, `INTENT_RECOGNISED`, `CLARIFICATION_ASKED`, `AUTH_STARTED`, `AUTH_PASSED`, `AUTH_FAILED`, `AUTH_VIOLATION_ATTEMPT`, `TOOL_CALLED`, `CONFIRMATION_REQUESTED`, `CONFIRMED`, `DENIED`, `ACTION_EXECUTED`, `ACTION_FAILED`, `GUARD_BLOCKED`, `ESCALATED`, `CALL_ENDED`.

## 14. Frontend
White background, dark grey text, one dark teal accent, no decorative graphics.
Call console, secure keypad modal, back-office panel, agent desk, analytics page (stretch).

## 15. Failure handling and resilience
Timeouts: STT 5 s, LLM 8 s, tool 3 s, one bounded retry for reads, none for writes.

## 16. Testing and benchmark
Unit/contract, scenario tests, security tests, `bench/cases.yaml`, `bench/run_bench.py`, `bench/reports/report.md`.

## 17. Configuration (.env.example)
`DATABASE_URL`, `SESSION_SECRET`, `CONFIRMATION_HMAC_SECRET`, `LLM_PROVIDER`, `LLM_API_KEY`, `LLM_MODEL`, `STT_PROVIDER`, `STT_API_KEY`, `TTS_PROVIDER`, `TTS_API_KEY`, `TTS_VOICE`, `EMBEDDING_PROVIDER`, `EMBEDDING_API_KEY`, `ENDPOINT_SILENCE_MS=600`, `CONFIRMATION_TTL_S=120`, `AUTH_IDLE_TIMEOUT_S=600`, `MAX_AUTH_ATTEMPTS=3`, `KB_MIN_SIMILARITY`, `ASR_MIN_CONFIDENCE`, `LOG_LEVEL`.

## 18. Build plan
### 18.1 Workspace rules
- Follow `docs/SPEC.md`, especially the control contract in section 1.1. If a request conflicts with it, stop and ask.
- The LLM must never receive customer ids or full account or card numbers; use refs and last-4 only.
- Write actions only through the policy gateway with confirmation token, idempotency key and audit.
- No secrets, PINs, OTPs or CVVs in code, logs or fixtures. Use synthetic data only.
- Wrap every external provider behind an interface and provide a Fake for tests.
- Add tests with every feature; run them before finishing; summarise in a walkthrough.
- Keep UI plain: white background, dark text, one teal accent, no decorative graphics.
- Do not claim features or metrics that were not built or measured.

### 18.2 Milestones
- M0: Scaffold and data
- M1: Mock bank, policy gateway, MCP servers
- M2: Knowledge base
- M3: Orchestrator in text mode
- M4: Voice pipeline
- M5: Frontend, agent desk, back-office panel
- M6: Benchmark and hardening
