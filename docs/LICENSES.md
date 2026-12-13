# Dependency License Audit

Core runtime dependencies are permissive (MIT / Apache-2.0 / BSD-3-Clause) except `edge-tts`, which is retained strictly as an optional demo/offline fallback (`TTS_PROVIDER=edge`). Production deployments should set `TTS_PROVIDER=azure` or `TTS_PROVIDER=sarvam` (official REST adapters using `httpx`, BSD-3-Clause) and remove `edge-tts` from the production image.

| Package | Role | License | Notes |
| --- | --- | --- | --- |
| `fastapi`, `pydantic`, `pydantic-settings` | API & schema validation | MIT | Production |
| `uvicorn`, `httpx`, `websockets` | ASGI server & HTTP client | BSD-3-Clause | Production |
| `sqlalchemy`, `asyncpg`, `alembic` | Async Postgres ORM & migrations | MIT / Apache-2.0 | Production |
| `pgvector` | Vector similarity extension | PostgreSQL | Production |
| `redis` | Session/OTP/idempotency store | MIT | Production |
| `google-genai` | Gemini LLM, Embeddings & STT | Apache-2.0 | Production |
| `silero-vad`, `onnxruntime` | Server-side VAD | MIT | Production |
| `structlog`, `pyyaml` | Structured logs & config | MIT / Apache-2.0 | Production |
| `edge-tts` | Demo TTS fallback | GPL-3.0 | Demo/fallback only; use `azure` or `sarvam` in production |
| `react`, `react-dom`, `vite`, `typescript` | Frontend UI | MIT / Apache-2.0 | Production |
