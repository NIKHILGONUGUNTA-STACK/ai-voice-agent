from pathlib import Path

from app.agent.prompts import build_system_prompt
from app.config_loader import (
    get_message,
    load_confirmation_phrases,
    load_intents_config,
    load_policy_rules,
    load_routing_rules,
)


def test_locale_catalogs_and_prompts_load():
    for lang in ("en", "hi", "hinglish"):
        cat = load_confirmation_phrases(lang)
        assert len(cat["confirm"]) > 0
        assert len(cat["deny"]) > 0
        assert "{last4}" not in get_message(
            lang, "readback.block_debit_card", last4="1234", mode="temporary"
        )
        assert get_message(lang, "cancelled")
        assert get_message(lang, "security_warning")
        assert get_message(lang, "guard_unconfirmed")

    ver, prompt = build_system_prompt("en", disclosure_spoken=False)
    assert ver == "v1"
    assert "Demo Bank" in prompt


def test_routing_policy_and_intents_config():
    routing = load_routing_rules()
    depts = {r["department"] for r in routing["routes"]}
    assert "Fraud and Disputes" in depts
    assert routing["default_department"] == "General Support"

    policy = load_policy_rules()
    assert policy["sensitive_writes"]["reject_if_block_mode"] == "permanent"

    intents = load_intents_config()
    assert "BLOCK_DEBIT_CARD" in intents["intents"]
    assert "card_ref" in intents["entities"]


def test_no_hardcoded_phrases_or_departments_in_runtime_modules():
    app_dir = Path(__file__).resolve().parents[1] / "app"
    gateway_src = (app_dir / "policy" / "gateway.py").read_text(encoding="utf-8")
    confirm_src = (app_dir / "agent" / "confirmation.py").read_text(encoding="utf-8")
    handoff_src = (app_dir / "mcp_servers" / "handoff_mcp.py").read_text(encoding="utf-8")

    assert "karne ja raha hoon" not in gateway_src
    assert "kar do" not in confirm_src
    assert "Fraud and Disputes" not in handoff_src
