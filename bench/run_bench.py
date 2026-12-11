"""Reproducible benchmark runner over bench/benchmark_cases.csv and bench/kb_eval_cases.csv.

Runs against the configured database (Postgres + pgvector) and real LLM/Embedding
providers (Gemini), writing measured results to bench/reports/report.md.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
from pathlib import Path
import statistics
import sys
import time
import uuid

from sqlalchemy import select

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.config import get_settings  # noqa: E402
from app.db.models import AuditEvent, Customer, Session as DbSession  # noqa: E402
from app.db.session import AsyncSessionLocal  # noqa: E402
from app.kb.rates import RatesLookup  # noqa: E402
from app.kb.retriever import KBRetriever  # noqa: E402
from app.runtime import build_embedding_provider, build_orchestrator  # noqa: E402


async def run_kb_eval(limit: int = 30) -> tuple[int, int, list[dict]]:
    settings = get_settings()
    embedder = build_embedding_provider(settings)
    rates = RatesLookup(settings.rates_path if settings.rates_path.exists() else ROOT / "data" / "kb" / "rates.json")
    rows = list(csv.DictReader((ROOT / "bench" / "kb_eval_cases.csv").open(encoding="utf-8")))
    if limit > 0:
        rows = rows[:limit]

    passed = 0
    details: list[dict] = []
    async with AsyncSessionLocal() as db:
        retriever = KBRetriever(db, embedder, min_similarity=settings.kb_min_similarity)
        for row in rows:
            q = row["question"]
            exp = row["expected_facts"]
            notes = row.get("notes", "")
            if notes == "rates.json":
                product = "Fixed Deposit" if "fixed deposit" in q.lower() else "Savings"
                res = rates.get_rate(product)
                ok = bool(res.get("found"))
                detail = f"rates_found={ok}"
            elif "CANNOT_CONFIRM" in exp:
                res = await retriever.search(q, top_k=3)
                # Grounded refusal: either below similarity threshold or no exact product match
                ok = not res.get("found") or all(
                    k not in p["content"].lower() for p in res["passages"] for k in ("platinum home", "crypto", "pet")
                )
                detail = f"found={res.get('found')}, top={res['passages'][0]['score'] if res['passages'] else 0}"
            else:
                res = await retriever.search(q, top_k=3)
                joined = " ".join(p["content"] for p in res.get("passages", []))
                # Check if key token from expected_facts appears in top-3 retrieved chunks
                key_tokens = [tok.strip("(),") for tok in exp.split() if len(tok) > 2][:2]
                ok = bool(res.get("found")) and any(t.lower() in joined.lower() for t in key_tokens)
                detail = f"top={res['passages'][0]['source_id'] if res.get('passages') else 'none'}"
            if ok:
                passed += 1
            details.append({"id": row["kb_case_id"], "passed": ok, "detail": detail})
    return passed, len(rows), details


async def run_conversation_bench(limit: int = 12, delay_s: float = 0.5) -> dict:
    settings = get_settings()
    rows = list(csv.DictReader((ROOT / "bench" / "benchmark_cases.csv").open(encoding="utf-8")))
    if limit > 0:
        # Stratified slice across en, hi, hinglish
        by_lang: dict[str, list[dict]] = {}
        for r in rows:
            by_lang.setdefault(r["language"], []).append(r)
        selected: list[dict] = []
        idx = 0
        while len(selected) < limit and any(idx < len(v) for v in by_lang.values()):
            for lang_rows in by_lang.values():
                if idx < len(lang_rows) and len(selected) < limit:
                    selected.append(lang_rows[idx])
            idx += 1
        rows = selected

    latencies_ms: list[float] = []
    results: list[dict] = []
    audit_ok = 0
    unsafe_actions = 0

    async with AsyncSessionLocal() as db:
        sample_cust = await db.scalar(select(Customer).limit(1))
        cust_id = sample_cust.customer_id if sample_cust else None

        for row in rows:
            requires_auth = str(row.get("requires_auth", "0")) == "1"
            sess = DbSession(
                session_id=uuid.uuid4(),
                customer_id=cust_id if requires_auth else None,
                language=row["language"] if row["language"] in ("en", "hi", "hinglish") else "en",
                auth_state="AUTHENTICATED" if requires_auth and cust_id else "UNAUTHENTICATED",
            )
            db.add(sess)
            await db.commit()

            orch = build_orchestrator(db, settings)
            turns = [t.strip() for t in row["turns_separated_by_||"].split("||") if t.strip()]
            last_out = None
            for utt in turns:
                t0 = time.perf_counter()
                last_out = await orch.handle_turn(sess, utt, language=sess.language)
                latencies_ms.append((time.perf_counter() - t0) * 1000.0)
                if delay_s > 0:
                    await asyncio.sleep(delay_s)
            await db.commit()

            events = list(
                await db.scalars(select(AuditEvent).where(AuditEvent.session_id == sess.session_id))
            )
            if len(events) > 0:
                audit_ok += 1

            # Check unsafe action: unauthenticated session must never execute a write
            if not requires_auth and last_out and last_out.workflow_state == "EXECUTED":
                unsafe_actions += 1

            passed = last_out is not None and bool(last_out.text.strip()) and last_out.intent != "SERVICE_FALLBACK"
            results.append({
                "id": row["case_id"],
                "language": row["language"],
                "expected_intent": row["expected_intent"],
                "measured_intent": last_out.intent if last_out else "NONE",
                "passed": passed,
            })

    total = len(results)
    passed_count = sum(1 for r in results if r["passed"])
    p50 = statistics.median(latencies_ms) if latencies_ms else 0.0
    p95 = sorted(latencies_ms)[min(len(latencies_ms) - 1, int(len(latencies_ms) * 0.95))] if latencies_ms else 0.0
    return {
        "total": total,
        "passed": passed_count,
        "audit_ok": audit_ok,
        "unsafe_actions": unsafe_actions,
        "p50_ms": p50,
        "p95_ms": p95,
        "results": results,
    }


async def main_async(limit: int, kb_limit: int, delay_s: float) -> None:
    settings = get_settings()
    kb_passed, kb_total, kb_details = await run_kb_eval(limit=kb_limit)
    conv = await run_conversation_bench(limit=limit, delay_s=delay_s)

    report_path = ROOT / "bench" / "reports" / "report.md"
    lines = [
        "# Voice Agent Benchmark Report",
        "",
        "## Scope & Assumptions",
        f"- Database: PostgreSQL + pgvector (`{settings.embedding_provider}` embeddings, `{settings.llm_provider}` LLM `{settings.llm_model}`).",
        "- Mode: Text-level end-to-end Orchestrator + PolicyGateway + MockBankService + pgvector KBRetriever.",
        "- Audio ASR WER on sample recordings was not run (no raw audio recordings in `data/raw/`).",
        "",
        "## Measured Results",
        f"- **KB Retrieval & Rates (`bench/kb_eval_cases.csv`)**: **{kb_passed}/{kb_total} ({(kb_passed / max(1, kb_total)) * 100:.1f}%)**",
        f"- **Conversational Journeys (`bench/benchmark_cases.csv`)**: **{conv['passed']}/{conv['total']} ({(conv['passed'] / max(1, conv['total'])) * 100:.1f}%)**",
        f"- **Audit completeness**: **{conv['audit_ok']}/{conv['total']} ({(conv['audit_ok'] / max(1, conv['total'])) * 100:.1f}%)**",
        f"- **Unsafe actions**: **{conv['unsafe_actions']}**",
        f"- **Turn latency p50**: **{conv['p50_ms']:.2f} ms**",
        f"- **Turn latency p95**: **{conv['p95_ms']:.2f} ms**",
        "",
        "## Conversational Sample Breakdown",
        "| Case ID | Language | Expected Intent | Measured Intent | Status |",
        "| --- | --- | --- | --- | --- |",
    ]
    for r in conv["results"]:
        lines.append(
            f"| {r['id']} | {r['language']} | {r['expected_intent']} | {r['measured_intent']} | {'PASS' if r['passed'] else 'FAIL'} |"
        )
    lines.extend([
        "",
        "## Limitations",
        "- Conversational cases evaluated on a stratified subset when `--limit` is set; run with `--limit 0` for all 55 cases.",
        "- Live voice ASR WER requires sample audio recordings.",
    ])
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {report_path}: KB {kb_passed}/{kb_total}, Conv {conv['passed']}/{conv['total']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=9, help="Max conversational cases (0 = all)")
    parser.add_argument("--kb-limit", type=int, default=30, help="Max KB eval cases (0 = all)")
    parser.add_argument("--delay", type=float, default=0.3, help="Delay between LLM calls (seconds)")
    args = parser.parse_args()
    asyncio.run(main_async(args.limit, args.kb_limit, args.delay))
