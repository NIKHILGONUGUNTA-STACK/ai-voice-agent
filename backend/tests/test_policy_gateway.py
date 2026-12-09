import uuid
from decimal import Decimal

from hypothesis import given
from hypothesis import settings as hyp_settings
from hypothesis import strategies as st
from sqlalchemy import JSON, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.db.models import (
    Account,
    AuditEvent,
    Confirmation,
    Customer,
    DebitCard,
)
from app.db.models import (
    Session as DbSession,
)
from app.policy.gateway import PolicyGateway
from app.policy.masking import (
    contains_long_digit_run,
    mask_last4,
    mask_mobile,
    redact_digits,
)
from app.policy.registry import llm_declarations

SECRET = "test-hmac-secret-do-not-use-in-prod"


async def _make_db() -> AsyncSession:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    # Patch JSONB -> JSON for SQLite test engine
    async with engine.begin() as conn:
        for tbl in (
            Customer.__table__,
            Account.__table__,
            DebitCard.__table__,
            DbSession.__table__,
            Confirmation.__table__,
            AuditEvent.__table__,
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
        Customer(
            customer_id="C2",
            cif_id="CIF2",
            name="Amit Rao",
            mobile="9123456789",
            preferred_language="en",
        ),
        Account(
            account_id="C1_acct_1",
            customer_id="C1",
            account_number="111122223333",
            last4="3333",
            account_type="Digital",
            balance=Decimal("25000.00"),
            status="ACTIVE",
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
    await db.commit()
    return db


def test_llm_declarations_exclude_identity_and_secrets():
    decls = llm_declarations()
    assert len(decls) == 12
    for d in decls:
        props = set(d["parameters"].get("properties", {}).keys())
        assert "customer_id" not in props
        assert "token" not in props
        assert "idem_key" not in props


def test_masking_and_redaction():
    assert mask_last4("123456789012") == "9012"
    assert mask_mobile("9876543210") == "******3210"
    assert redact_digits("My OTP is 482910 and PIN 1234") == (
        "My OTP is [REDACTED_DIGITS] and PIN [REDACTED_DIGITS]"
    )
    assert contains_long_digit_run("Account 1234567890") is True
    assert contains_long_digit_run("Card ending 4455") is False


async def test_unauthenticated_read_and_write_blocked():
    db = await _make_db()
    sess = DbSession(session_id=uuid.uuid4(), customer_id=None, language="en", auth_state="UNAUTHENTICATED")
    db.add(sess)
    await db.commit()

    gw = PolicyGateway(db, hmac_secret=SECRET)
    res_read = await gw.call(sess, "get_accounts", {})
    assert res_read.status == "error"
    assert res_read.error_code == "UNAUTHENTICATED"

    res_write = await gw.call(sess, "block_debit_card", {"card_ref": "card_1", "mode": "temporary"})
    assert res_write.status == "error"
    assert res_write.error_code == "UNAUTHENTICATED"

    events = list(await db.scalars(select(AuditEvent)))
    assert len(events) == 2
    assert all(e.event_type == "AUTH_VIOLATION_ATTEMPT" for e in events)


async def test_cross_customer_ref_rejected():
    db = await _make_db()
    # C2 has no debit cards, so card_1 is not owned by C2
    sess = DbSession(session_id=uuid.uuid4(), customer_id="C2", language="en", auth_state="AUTHENTICATED")
    db.add(sess)
    await db.commit()

    gw = PolicyGateway(db, hmac_secret=SECRET)
    res = await gw.call(sess, "block_debit_card", {"card_ref": "card_1", "mode": "temporary"})
    assert res.status == "error"
    assert res.error_code == "NOT_FOUND"


async def test_confirmed_write_happy_path_and_replay_protection():
    db = await _make_db()
    sess = DbSession(
        session_id=uuid.uuid4(),
        customer_id="C1",
        language="hinglish",
        auth_state="AUTHENTICATED",
    )
    db.add(sess)
    await db.commit()

    gw = PolicyGateway(db, hmac_secret=SECRET)
    prep = await gw.call(sess, "block_debit_card", {"card_ref": "card_1", "mode": "permanent"})
    assert prep.status == "awaiting_confirmation"
    assert prep.confirmation_token is not None
    assert prep.idem_key is not None
    assert "4455" in (prep.readback_text or "")

    # Tampered args must fail
    bad_args = await gw.execute_confirmed(
        sess,
        raw_token=prep.confirmation_token,
        tool="block_debit_card",
        args={"card_ref": "card_1", "mode": "temporary"},
        idem_key=prep.idem_key,
    )
    assert bad_args.status == "error"
    assert bad_args.error_code == "CONFIRMATION_INVALID"

    # Exact args succeed
    ok = await gw.execute_confirmed(
        sess,
        raw_token=prep.confirmation_token,
        tool="block_debit_card",
        args={"card_ref": "card_1", "mode": "permanent"},
        idem_key=prep.idem_key,
    )
    assert ok.status == "ok"
    assert ok.data["status"] == "BLOCKED"
    assert ok.data["block_mode"] == "permanent"

    # Replay of same token fails
    replay = await gw.execute_confirmed(
        sess,
        raw_token=prep.confirmation_token,
        tool="block_debit_card",
        args={"card_ref": "card_1", "mode": "permanent"},
        idem_key=prep.idem_key,
    )
    assert replay.status == "error"
    assert replay.error_code == "CONFIRMATION_INVALID"

    # Further writes on permanently blocked card are rejected by policy
    after = await gw.call(
        sess, "update_channel_control", {"card_ref": "card_1", "channel": "ecom", "enabled": True}
    )
    assert after.status == "error"
    assert after.error_code == "POLICY_DENIED"


@hyp_settings(max_examples=25, deadline=None)
@given(
    auth_state=st.sampled_from(["UNAUTHENTICATED", "IDENTIFIED", "LOCKED"]),
    mode=st.sampled_from(["temporary", "permanent"]),
    fake_token=st.text(min_size=0, max_size=40),
)
async def test_property_no_write_without_auth_and_valid_token(
    auth_state: str, mode: str, fake_token: str
):
    db = await _make_db()
    sess = DbSession(
        session_id=uuid.uuid4(),
        customer_id="C1" if auth_state != "UNAUTHENTICATED" else None,
        language="en",
        auth_state=auth_state,
    )
    db.add(sess)
    await db.commit()

    gw = PolicyGateway(db, hmac_secret=SECRET)
    res = await gw.execute_confirmed(
        sess,
        raw_token=fake_token,
        tool="block_debit_card",
        args={"card_ref": "card_1", "mode": mode},
        idem_key=f"idem-{uuid.uuid4()}",
    )
    assert res.status == "error"
    card = await db.scalar(select(DebitCard).where(DebitCard.card_id == "C1_dc_1"))
    assert card is not None
    assert card.status == "ACTIVE"
