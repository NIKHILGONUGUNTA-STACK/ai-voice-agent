import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import JSON
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.agent.llm import GeminiLLMProvider
from app.agent.orchestrator import Orchestrator
from app.config import Settings, get_settings
from app.db.models import AuditEvent, Confirmation, Customer, DebitCard, Turn
from app.db.models import Session as DbSession
from app.policy.gateway import PolicyGateway
from app.policy.registry import llm_declarations
from app.runtime import build_llm_provider


class _FakeModels:
    def __init__(self, responses: list[object]) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []

    async def generate_content(self, *, model, contents, config):
        self.calls.append({"model": model, "contents": contents, "config": config})
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class _FakeClient:
    def __init__(self, responses: list[object]) -> None:
        self.models = _FakeModels(responses)
        self.aio = SimpleNamespace(models=self.models)


async def test_gemini_provider_tool_call_and_fallback_chain():
    fake_client = _FakeClient([
        RuntimeError("primary model transient error"),
        SimpleNamespace(
            function_calls=[SimpleNamespace(name="get_rate", args={"product": "Fixed Deposit"})],
            text="",
        ),
        SimpleNamespace(
            function_calls=[],
            text="As of 2026-04-23, the 1-year Fixed Deposit rate is 7.00%.",
        ),
    ])

    provider = GeminiLLMProvider(
        api_key="dummy-key",
        model="gemini-2.5-flash",
        fallback_models=["gemini-2.0-flash"],
        timeout_s=5.0,
        client=fake_client,
    )

    r1 = await provider.generate(
        system_prompt="You are a banking assistant.",
        history=[{"role": "user", "content": "Tell me FD rates please"}],
        tools=llm_declarations(),
        language="en",
    )
    assert len(r1.tool_calls) == 1
    assert r1.tool_calls[0].name == "get_rate"
    assert fake_client.models.calls[0]["model"] == "gemini-2.5-flash"
    assert fake_client.models.calls[1]["model"] == "gemini-2.0-flash"

    r2 = await provider.generate(
        system_prompt="You are a banking assistant.",
        history=[{"role": "user", "content": "Tell me FD rates please"}],
        tools=llm_declarations(),
        tool_results=[
            {
                "tool": "get_rate",
                "args": {"product": "Fixed Deposit"},
                "result": {"status": "ok", "data": {"found": True, "as_of": "2026-04-23"}},
            }
        ],
        language="en",
    )
    assert "7.00%" in r2.text


def test_build_llm_provider_factory():
    with pytest.raises(ValueError, match="LLM_API_KEY"):
        build_llm_provider(Settings(llm_provider="gemini", llm_api_key=""))

    prov = build_llm_provider(Settings(llm_provider="gemini", llm_api_key="test-key"))
    assert isinstance(prov, GeminiLLMProvider)

    with pytest.raises(ValueError, match="Unsupported LLM_PROVIDER"):
        build_llm_provider(Settings(llm_provider="unknown"))


async def test_orchestrator_four_step_tool_loop():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        for tbl in (
            Customer.__table__,
            DebitCard.__table__,
            DbSession.__table__,
            Turn.__table__,
            Confirmation.__table__,
            AuditEvent.__table__,
        ):
            for col in tbl.columns:
                if col.type.__class__.__name__ == "JSONB":
                    col.type = JSON()
            await conn.run_sync(tbl.create)

    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as db:
        sess = DbSession(session_id=uuid.uuid4(), language="en", auth_state="UNAUTHENTICATED")
        db.add(sess)
        await db.commit()

        # 2 tool steps followed by final text answer
        fake_client = _FakeClient([
            SimpleNamespace(
                function_calls=[SimpleNamespace(name="get_rate", args={"product": "Savings"})],
                text="",
            ),
            SimpleNamespace(
                function_calls=[
                    SimpleNamespace(name="search_banking_knowledge", args={"query": "BSBDA"})
                ],
                text="",
            ),
            SimpleNamespace(
                function_calls=[],
                text="BSBDA has zero minimum balance and savings rate is 2.5%.",
            ),
        ])
        llm = GeminiLLMProvider(api_key="dummy-key", client=fake_client)

        async def pub_handler(tool: str, args: dict, lang: str):
            return {"found": True, "tool": tool}

        gw = PolicyGateway(db, hmac_secret="test-secret", public_handler=pub_handler)
        orch = Orchestrator(db, gw, llm)
        out = await orch.handle_turn(sess, "Compare savings rates and zero balance account")
        assert len(out.tool_events) == 2
        assert "BSBDA" in out.text


async def test_live_gemini_unseen_paraphrases_if_key_present():
    settings = get_settings()
    if not settings.llm_api_key:
        pytest.skip("LLM_API_KEY not set in environment")

    llm = GeminiLLMProvider(
        api_key=settings.llm_api_key,
        model="gemini-3.5-flash-lite",
        fallback_models=["gemini-3.5-flash"],
        timeout_s=settings.llm_timeout_s,
    )
    # Unseen Hindi paraphrase never in FakeLLMProvider
    resp = await llm.generate(
        system_prompt="You are a banking assistant. Use tools for rates or KB questions.",
        history=[{"role": "user", "content": "मुझे एक साल की एफडी पर कितना ब्याज मिलेगा?"}],
        tools=llm_declarations(),
        language="hi",
    )
    assert resp.tool_calls or resp.text
