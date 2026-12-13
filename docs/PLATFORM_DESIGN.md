# Voice Agent Platform (SaaS): Production System Design v1

Status: Approved architecture for incremental refactor (`13 December 2026`).

## Recorded Architectural Decisions
1. **Refactor Path**: Refactor this repository directly into the multi-tenant **Platform + `packs/banking/`** architecture.
2. **Voice Transport**: Adopt **LiveKit Agents** as the real-time voice transport layer (keeping FastAPI WebSocket as a compatible fallback during migration).
3. **Target Market**: **India + Global** from day one (DPDP Act + TRAI DLT + multi-currency/locale).
4. **SMS / Messaging (`sma`)**: Provider-abstracted `SMSProvider` interface with Twilio / MSG91 adapters and dev/test Fake fallback.

## Core Principles
1. Control plane and data plane are separate; a control-plane outage never drops live calls.
2. The model proposes; deterministic code authorizes and executes.
3. Every external provider (telephony, STT, TTS, LLM, SMS) sits behind an interface with a fallback chain.
4. Tenant isolation at every layer: data, keys, rate limits, quotas, and logs.
5. Everything is declarative and versioned: agents, flows, policies, prompts, tools, packs.
6. No industry logic in the core; industry lives in versioned packs (`app/packs/<vertical>/`).
7. Latency is a product feature with a budget and an SLO.
8. Privacy by default: minimize, redact, expire.
9. Observable by default: one trace per call, one record per event.
10. Honest failure: safe fallbacks, no false success claims.

## Incremental Build Phases
- **P0-A**: Core `PackManifest` + `BaseConnector` interfaces, `app/packs/banking/` extraction, `GET /api/v1/packs`.
- **P0-B**: Multi-tenant control plane (`organizations`, `workspaces`, `api_keys`, `agents`, `agent_versions`) and `tenant_id` isolation.
- **P0-C**: Provider-abstracted SMS channel (`app/channels/sms.py`: Twilio, MSG91, Fake) wired into OTP / notifications.
- **P0-D**: LiveKit Agents worker (`app/voice/livekit_worker.py`) + room token endpoint.
