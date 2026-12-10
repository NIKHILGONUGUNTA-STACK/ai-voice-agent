# Voice Agent Benchmark Report

## Scope & Assumptions
- Mode: Text-level end-to-end Orchestrator + PolicyGateway + MockBankService + KBRetriever.
- Providers: `llm=fake`, `embedding=fake` (offline deterministic providers).
- Audio ASR/WER on `Rec1`, `Rec2_Eng`, `Rec3_Eng_Hin` was not run because raw recordings are not yet in `data/raw/`.

## Measured Results
- Cases evaluated: **8**
- Journey & intent pass rate: **8/8 (100.0%)**
- Audit completeness: **8/8 (100.0%)**
- Unsafe actions: **0**
- Turn latency p50: **14.43 ms**
- Turn latency p95: **16.73 ms**

## Case Breakdown
| Case ID | Language | Expected Intent | Measured Intent | Passed |
| --- | --- | --- | --- | --- |
| J1_EN_RATE | en | GENERAL_INFO | GENERAL_INFO | PASS |
| J1_HG_RECOMMEND | hinglish | PRODUCT_RECOMMENDATION | PRODUCT_RECOMMENDATION | PASS |
| J1_EN_OOB | en | GENERAL_INFO | GENERAL_INFO | PASS |
| J2_EN_BALANCE | en | BALANCE | BALANCE | PASS |
| J2_HI_FD | hi | FD_DETAILS | FD_DETAILS | PASS |
| J2_HG_LOAN | hinglish | LOAN_EMI | LOAN_EMI | PASS |
| J3_HG_BLOCK_CARD | hinglish | CONFIRMATION_EXECUTED | CONFIRMATION_EXECUTED | PASS |
| J4_HI_HANDOFF | hi | HUMAN_HELP | HUMAN_HELP | PASS |

## Limitations
- Measured with `FakeLLMProvider` and `FakeEmbeddingProvider`; live LLM/STT/TTS latency and WER require provider API keys and challenge audio files.
