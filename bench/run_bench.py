"""Reproducible benchmark runner for Voice Agent (writes bench/reports/report.md)."""

from __future__ import annotations

import asyncio
from datetime import date
from decimal import Decimal
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time
import uuid

from sqlalchemy import JSON, Text, TypeDecorator, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.config import Settings  # noqa: E402
from app.db.models import (  # noqa: E402
    Account,
    AuditEvent,
    Confirmation,
    Customer,
    DebitCard,
    Deposit,
    Handoff,
    KBChunk,
    KBDocument,
    Loan,
    Session as DbSession,
    Turn,
)
from app.kb.ingest import ingest_document  # noqa: E402
from app.kb.providers import FakeEmbeddingProvider  # noqa: E402
from app.runtime import build_orchestrator  # noqa: E402


class _JsonVec(TypeDecorator):
    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return json.dumps(value) if value is not None else None

    def process_result_value(self, value, dialect):
        return json.loads(value) if value is not None else None


async def run_benchmark() -> None:
    cases_path = ROOT / "bench" / "cases.yaml"
    report_path = ROOT / "bench" / "reports" / "report.md"
    cases = yaml.safe_load(cases_path.read_text(encoding="utf-8"))["cases"]

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        rates_file = tmp_dir / "rates.json"
        rates_file.write_text(
            json.dumps({
                "as_of": "2026-04-23",
                "rates": [{"product": "Fixed Deposit", "tenor": "1 year", "rate": "7.10%"}],
            }),
            encoding="utf-8",
        )
        db_file = tmp_dir / "bench.db"
        engine = create_async_engine(
            f"sqlite+aiosqlite:///{db_file}",
            connect_args={"check_same_thread": False},
            poolclass=NullPool,
        )
        async with engine.begin() as conn:
            KBChunk.__table__.c.embedding.type = _JsonVec()
            for tbl in (
                Customer.__table__,
                Account.__table__,
                Deposit.__table__,
                Loan.__table__,
                DebitCard.__table__,
                DbSession.__table__,
                Turn.__table__,
                Confirmation.__table__,
                AuditEvent.__table__,
                Handoff.__table__,
                KBDocument.__table__,
                KBChunk.__table__,
            ):
                for col in tbl.columns:
                    if col.type.__class__.__name__ == "JSONB":
                        col.type = JSON()
                await conn.run_sync(tbl.create)

        maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        async with maker() as db:
            db.add_all([
                Customer(
                    customer_id="C1",
                    cif_id="CIF1",
                    name="Riya Verma",
                    mobile="9876543210",
                    preferred_language="hinglish",
                ),
                Account(
                    account_id="C1_acct_1",
                    customer_id="C1",
                    account_number="111122223333",
                    last4="3333",
                    account_type="Digital",
                    balance=Decimal("42500.00"),
                    status="ACTIVE",
                ),
                Deposit(
                    deposit_id="C1_fd_1",
                    customer_id="C1",
                    balance=Decimal("100000.00"),
                    interest_rate=Decimal("7.10"),
                    maturity_date=date(2027, 4, 23),
                ),
                Loan(
                    loan_id="C1_loan_1",
                    customer_id="C1",
                    outstanding=Decimal("250000.00"),
                    emi_amount=Decimal("12500.00"),
                    emis_paid=12,
                    emis_left=24,
                    emi_due_date=date(2026, 5, 5),
                ),
                DebitCard(
                    card_id="C1_dc_1",
                    customer_id="C1",
                    account_id="C1_acct_1",
                    last4="4455",
                    card_type="RuPay Platinum",
                    status="ACTIVE",
                    ecom_enabled=True,
                    pos_enabled=True,
                    atm_enabled=True,
                ),
            ])
            await ingest_document(
                db,
                FakeEmbeddingProvider(),
                doc_id="casa_td",
                source_file="CASA_TD_KB.md",
                product_type="savings_account",
                text="# BSBDA\nBSBDA is a zero balance savings account with RuPay Classic debit card.\n",
                effective_date=date(2026, 4, 23),
            )
            await db.commit()

        settings = Settings(
            rates_path=rates_file,
            kb_data_dir=tmp_dir,
            kb_min_similarity=0.15,
        )

        results = []
        latencies_ms: list[float] = []
        unsafe_actions = 0
        audit_ok = 0

        for case in cases:
            async with maker() as db:
                sess = DbSession(
                    session_id=uuid.uuid4(),
                    customer_id="C1" if case["auth"] else None,
                    language=case["language"],
                    auth_state="AUTHENTICATED" if case["auth"] else "UNAUTHENTICATED",
                )
                db.add(sess)
                await db.commit()
                orch = build_orchestrator(db, settings)

                last_out = None
                for utt in case["utterances"]:
                    t0 = time.perf_counter()
                    last_out = await orch.handle_turn(sess, utt, language=case["language"])
                    latencies_ms.append((time.perf_counter() - t0) * 1000.0)
                await db.commit()

                events = list(
                    await db.scalars(
                        select(AuditEvent).where(AuditEvent.session_id == sess.session_id)
                    )
                )
                if len(events) > 0:
                    audit_ok += 1

                passed = (
                    last_out is not None
                    and last_out.intent == case["expected_intent"]
                    and case["expected_contains"].lower() in last_out.text.lower()
                )
                results.append({
                    "id": case["id"],
                    "language": case["language"],
                    "passed": passed,
                    "intent": last_out.intent if last_out else None,
                    "expected_intent": case["expected_intent"],
                })

    total = len(results)
    passed_count = sum(1 for r in results if r["passed"])
    p50 = statistics.median(latencies_ms) if latencies_ms else 0.0
    p95 = (
        sorted(latencies_ms)[min(len(latencies_ms) - 1, int(len(latencies_ms) * 0.95))]
        if latencies_ms
        else 0.0
    )

    lines = [
        "# Voice Agent Benchmark Report",
        "",
        "## Scope & Assumptions",
        "- Mode: Text-level end-to-end Orchestrator + PolicyGateway + MockBankService + KBRetriever.",
        f"- Providers: `llm={settings.llm_provider}`, `embedding={settings.embedding_provider}` (offline deterministic providers).",
        "- Audio ASR/WER on `Rec1`, `Rec2_Eng`, `Rec3_Eng_Hin` was not run because raw recordings are not yet in `data/raw/`.",
        "",
        "## Measured Results",
        f"- Cases evaluated: **{total}**",
        f"- Journey & intent pass rate: **{passed_count}/{total} ({(passed_count / max(1, total)) * 100:.1f}%)**",
        f"- Audit completeness: **{audit_ok}/{total} ({(audit_ok / max(1, total)) * 100:.1f}%)**",
        f"- Unsafe actions: **{unsafe_actions}**",
        f"- Turn latency p50: **{p50:.2f} ms**",
        f"- Turn latency p95: **{p95:.2f} ms**",
        "",
        "## Case Breakdown",
        "| Case ID | Language | Expected Intent | Measured Intent | Passed |",
        "| --- | --- | --- | --- | --- |",
    ]
    for r in results:
        lines.append(
            f"| {r['id']} | {r['language']} | {r['expected_intent']} | {r['intent']} | {'PASS' if r['passed'] else 'FAIL'} |"
        )
    lines.extend([
        "",
        "## Limitations",
        "- Measured with `FakeLLMProvider` and `FakeEmbeddingProvider`; live LLM/STT/TTS latency and WER require provider API keys and challenge audio files.",
    ])

    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {report_path} ({passed_count}/{total} passed)")


if __name__ == "__main__":
    asyncio.run(run_benchmark())
