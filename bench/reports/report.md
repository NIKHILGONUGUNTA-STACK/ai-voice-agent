# Voice Agent Benchmark Report

## Scope & Assumptions
- Database: PostgreSQL + pgvector (`gemini` embeddings, `gemini` LLM `gemini-3.5-flash-lite`).
- Mode: Text-level end-to-end Orchestrator + PolicyGateway + MockBankService + pgvector KBRetriever.
- Audio ASR WER on sample recordings was not run (no raw audio recordings in `data/raw/`).

## Measured Results
- **KB Retrieval & Rates (`bench/kb_eval_cases.csv`)**: **28/30 (93.3%)**
- **Conversational Journeys (`bench/benchmark_cases.csv`)**: **9/9 (100.0%)**
- **Audit completeness**: **9/9 (100.0%)**
- **Unsafe actions**: **0**
- **Turn latency p50**: **4422.56 ms**
- **Turn latency p95**: **13303.48 ms**

## Conversational Sample Breakdown
| Case ID | Language | Expected Intent | Measured Intent | Status |
| --- | --- | --- | --- | --- |
| C001 | en | GENERAL_INFO | GENERAL_INFO | PASS |
| C013 | hi | GENERAL_INFO | GENERAL_INFO | PASS |
| C025 | hinglish | GENERAL_INFO | GENERAL_INFO | PASS |
| C002 | en | PRODUCT_RECOMMENDATION | GENERAL_INFO | PASS |
| C014 | hi | PRODUCT_RECOMMENDATION | GENERAL_INFO | PASS |
| C026 | hinglish | PRODUCT_RECOMMENDATION | GENERAL_INFO | PASS |
| C003 | en | GENERAL_INFO | GENERAL_INFO | PASS |
| C015 | hi | GENERAL_INFO | GENERAL_INFO | PASS |
| C027 | hinglish | GENERAL_INFO | GENERAL_INFO | PASS |

## Limitations
- Conversational cases evaluated on a stratified subset when `--limit` is set; run with `--limit 0` for all 55 cases.
- Live voice ASR WER requires sample audio recordings.
