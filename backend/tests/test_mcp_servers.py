from app.mcp_servers.bank_mcp import mcp as bank_mcp
from app.mcp_servers.handoff_mcp import mcp as handoff_mcp
from app.mcp_servers.knowledge_mcp import mcp as knowledge_mcp
from app.policy.registry import TOOLS


async def test_mcp_servers_expose_expected_tools():
    bank_tools = {t.name for t in await bank_mcp.list_tools()}
    kb_tools = {t.name for t in await knowledge_mcp.list_tools()}
    handoff_tools = {t.name for t in await handoff_mcp.list_tools()}

    all_mcp = bank_tools | kb_tools | handoff_tools
    assert set(TOOLS.keys()) == all_mcp
    assert "block_debit_card" in bank_tools
    assert "search_banking_knowledge" in kb_tools
    assert "create_human_handoff" in handoff_tools
