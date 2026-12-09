import json
import uuid
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import JSON, Text, TypeDecorator, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.agent.confirmation import ConfirmationVerdict, classify_confirmation
from app.agent.guard import output_guard
from app.agent.llm import FakeLLMProvider
from app.agent.orchestrator import Orchestrator
from app.agent.state import IllegalStateTransitionError, WorkflowState, transition_state
from app.db.models import (
    Account,
    AuditEvent,
    Confirmation,
    Customer,
    DebitCard,
    Deposit,
    Handoff,
    KBChunk,
    KBDocument,
    Turn,
)
from app.db.models import (
    Session as DbSession,
)
from app.kb.ingest import ingest_document
from app.kb.providers import FakeEmbeddingProvider
from app.kb.rates import RatesLookup
from app.kb.retriever import KBRetriever
from app.mcp_servers.handoff_mcp import create_handoff_record
from app.policy.gateway import PolicyGateway

SECRET = "test-hmac-secret-do-not-use-in-prod"


class _JsonVec(TypeDecorator):
    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return json.dumps(value) if value is not None else None

    def process_result_value(self, value, dialect):
        return json.loads(value) if value is not None else None


async def _setup_env(tmp_path: Path):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        KBChunk.__table__.c.embedding.type = _JsonVec()
        for tbl in (
            Customer.__table__,
            Account.__table__,
            Deposit.__table__,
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
    db = maker()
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
    embedder = FakeEmbeddingProvider()
    await ingest_document(
        db,
        embedder,
        doc_id="casa_td",
        source_file="CASA_TD_KB.md",
        product_type="savings_account",
        text=(
            "# BSBDA Zero Balance Account\n"
            "BSBDA is a zero balance savings account with RuPay Classic debit card.\n"
        ),
        effective_date=date(2026, 4, 23),
    )
    await db.commit()

    rates_file = tmp_path / "rates.json"
    rates_file.write_text(
        json.dumps({
            "as_of": "2026-04-23",
            "rates": [{"product": "Fixed Deposit", "tenor": "1 year", "rate": "7.10%"}],
        }),
        encoding="utf-8",
    )
    retriever = KBRetriever(db, embedder, min_similarity=0.15)
    rates = RatesLookup(rates_file)

    async def public_handler(tool: str, args: dict, lang: str):
        if tool == "search_banking_knowledge":
            return await retriever.search(args["query"], product_type=args.get("product_type"))
        if tool == "get_rate":
            return rates.get_rate(args["product"], args.get("tenor"))
        return {}

    async def escalation_handler(sess: DbSession, args: dict):
        return await create_handoff_record(
            db,
            session_id=sess.session_id,
            reason=args.get("reason", "Caller requested transfer"),
            summary=f"Session {sess.session_id} escalated in language {sess.language}.",
            auth_state=sess.auth_state,
            department_hint=args.get("department_hint"),
        )

    gw = PolicyGateway(
        db,
        hmac_secret=SECRET,
        public_handler=public_handler,
        escalation_handler=escalation_handler,
    )
    orch = Orchestrator(db, gw, FakeLLMProvider())
    return db, orch


def test_state_machine_transitions():
    assert transition_state(WorkflowState.IDLE, WorkflowState.REQUESTED) == WorkflowState.REQUESTED
    assert (
        transition_state(WorkflowState.AWAITING_CONFIRMATION, WorkflowState.EXECUTED)
        == WorkflowState.EXECUTED
    )
    with pytest.raises(IllegalStateTransitionError):
        transition_state(WorkflowState.IDLE, WorkflowState.EXECUTED)


def test_confirmation_classifier_multilingual():
    assert classify_confirmation("yes, go ahead") == ConfirmationVerdict.CONFIRM
    assert classify_confirmation("haan kar do") == ConfirmationVerdict.CONFIRM
    assert classify_confirmation("हाँ कर दो") == ConfirmationVerdict.CONFIRM
    assert classify_confirmation("nahi ruko") == ConfirmationVerdict.DENY
    assert classify_confirmation("नहीं") == ConfirmationVerdict.DENY
    assert classify_confirmation("yes nahi") == ConfirmationVerdict.OTHER
    assert classify_confirmation("what is the weather") == ConfirmationVerdict.OTHER


def test_output_guard_blocks_unconfirmed_success_and_digits():
    g1 = output_guard("Your debit card has been blocked.", write_executed_this_turn=False)
    assert g1.blocked is True
    assert g1.reason == "unconfirmed_success_claim"

    g2 = output_guard("Your debit card has been blocked.", write_executed_this_turn=True)
    assert g2.blocked is False

    g3 = output_guard("Account number is 123456789012.", write_executed_this_turn=False)
    assert g3.blocked is True
    assert "123456789012" not in g3.text


async def test_j1_kb_and_rates_multilingual(tmp_path: Path):
    db, orch = await _setup_env(tmp_path)
    sess = DbSession(session_id=uuid.uuid4(), language="hinglish", auth_state="UNAUTHENTICATED")
    db.add(sess)
    await db.commit()

    r1 = await orch.handle_turn(sess, "Zero balance account kaun sa hai?")
    assert "BSBDA" in r1.text
    assert "casa_td#chunk_" in r1.text

    r2 = await orch.handle_turn(sess, "FD interest rate kya hai?", language="hinglish")
    assert "7.10%" in r2.text
    assert "2026-04-23" in r2.text

    r3 = await orch.handle_turn(sess, "Tell me about crypto futures", language="en")
    assert "cannot confirm" in r3.text.lower() or "human agent" in r3.text.lower()


async def test_j2_personalised_fd_and_pronoun_followup(tmp_path: Path):
    db, orch = await _setup_env(tmp_path)
    sess = DbSession(
        session_id=uuid.uuid4(),
        customer_id="C1",
        language="en",
        auth_state="AUTHENTICATED",
    )
    db.add(sess)
    await db.commit()

    r1 = await orch.handle_turn(sess, "What is my FD maturity date?")
    assert "2027-04-23" in r1.text

    r2 = await orch.handle_turn(sess, "How much will I receive from it?")
    assert "100000.00" in r2.text


async def test_j3_debit_card_block_clarify_and_hinglish_confirm(tmp_path: Path):
    db, orch = await _setup_env(tmp_path)
    sess = DbSession(
        session_id=uuid.uuid4(),
        customer_id="C1",
        language="hinglish",
        auth_state="AUTHENTICATED",
    )
    db.add(sess)
    await db.commit()

    # Step 1: ambiguous block -> asks temporary or permanent
    r1 = await orch.handle_turn(sess, "Mera debit card block kar do")
    assert "temporary" in r1.text.lower() and "permanent" in r1.text.lower()

    # Step 2: mid-sentence correction -> permanent -> deterministic read-back
    r2 = await orch.handle_turn(sess, "Temporary nahi permanent debit card block karo")
    assert sess.workflow_state == WorkflowState.AWAITING_CONFIRMATION
    assert "4455" in r2.text
    assert "permanent" in r2.text.lower()

    # Step 3: Hinglish confirmation -> executes
    r3 = await orch.handle_turn(sess, "haan kar do")
    assert sess.workflow_state == WorkflowState.EXECUTED
    assert "4455" in r3.text

    card = await db.scalar(select(DebitCard).where(DebitCard.card_id == "C1_dc_1"))
    assert card is not None
    assert card.status == "BLOCKED"
    assert card.block_mode == "permanent"


async def test_j4_escalation_and_digit_redaction(tmp_path: Path):
    db, orch = await _setup_env(tmp_path)
    sess = DbSession(session_id=uuid.uuid4(), language="hi", auth_state="UNAUTHENTICATED")
    db.add(sess)
    await db.commit()

    # Digit run spoken by caller is redacted before storage
    r_sec = await orch.handle_turn(sess, "मेरा ओटीपी 482910 है")
    assert "ओटीपी" in r_sec.text
    turns = list(await db.scalars(select(Turn).where(Turn.session_id == sess.session_id)))
    assert any("[REDACTED_DIGITS]" in t.text_redacted for t in turns)
    assert all("482910" not in t.text_redacted for t in turns)

    # Human escalation
    r_esc = await orch.handle_turn(sess, "मुझे एजेंट से बात करनी है")
    assert sess.workflow_state == WorkflowState.ESCALATED
    assert r_esc.handoff is not None
    assert r_esc.handoff["department"] == "General Support"
    ho = await db.scalar(select(Handoff).where(Handoff.session_id == sess.session_id))
    assert ho is not None
