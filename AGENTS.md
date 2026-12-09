# Voice Agent Workspace Rules

- Follow `docs/SPEC.md`, especially the control contract in section 1.1. If a request conflicts with it, stop and ask.
- The LLM must never receive customer ids or full account or card numbers; use refs and last-4 only.
- Write actions only through the policy gateway with confirmation token, idempotency key and audit.
- No secrets, PINs, OTPs or CVVs in code, logs or fixtures. Use synthetic data only.
- Wrap every external provider behind an interface and provide a Fake for tests.
- Add tests with every feature; run them before finishing; summarise in a walkthrough.
- Keep UI plain: white background, dark text, one teal accent, no decorative graphics.
- Do not claim features or metrics that were not built or measured.
