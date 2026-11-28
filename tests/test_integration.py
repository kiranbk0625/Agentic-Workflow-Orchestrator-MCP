"""Integration tests: real MCP server subprocess + real PostgreSQL checkpoints.

Skipped automatically when the Postgres container is not running.
"""
import uuid

import psycopg
import pytest
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from config import CHECKPOINT_URL, READONLY_URL
from graph import build_graph, initial_state
from llm import RuleBasedReasoner
from mcp_client import MCPToolClient, ToolCallError


def _db_up() -> bool:
    try:
        for url in (READONLY_URL, CHECKPOINT_URL):
            with psycopg.connect(url, connect_timeout=2):
                pass
        return True
    except psycopg.Error:
        return False


pytestmark = pytest.mark.skipif(not _db_up(), reason="Postgres container not running")


def cfg(thread):
    return {"configurable": {"thread_id": thread}}


async def test_mcp_client_lists_tools_and_calls_them():
    async with MCPToolClient() as c:
        names = await c.list_tool_names()
        assert {"get_delayed_shipments", "get_low_stock", "get_carrier_performance",
                "get_shipment_detail", "get_weather_forecast"} <= set(names)
        rows = await c.call("get_low_stock", {"city": "Chennai"})
        assert {r["city"] for r in rows} == {"Chennai"}
        assert "Severity guide" in await c.read_resource("runbook://triage")
        assert "shipments" in await c.read_resource("schema://tables")


async def test_mcp_client_surfaces_tool_validation_errors():
    async with MCPToolClient() as c:
        with pytest.raises(ToolCallError):
            await c.call("get_delayed_shipments", {"limit": 5000})
        with pytest.raises(ToolCallError):
            await c.call("get_weather_forecast", {"city": "Atlantis"})


async def test_full_workflow_over_mcp_with_postgres_checkpoints():
    thread = f"it-{uuid.uuid4().hex[:8]}"
    async with AsyncPostgresSaver.from_conn_string(CHECKPOINT_URL) as saver:
        await saver.setup()
        async with MCPToolClient() as client:
            g = build_graph(client, RuleBasedReasoner()).compile(checkpointer=saver)
            out = await g.ainvoke(initial_state("Why are Chennai shipments delayed?"), cfg(thread))
            p = out["proposal"]
            assert p["root_cause"] == "mixed"
            assert any(a["type"] == "raise_reorder_threshold" and a["requires_approval"] for a in p["actions"])
            snaps = [s async for s in g.aget_state_history(cfg(thread))]
            assert len(snaps) >= 7
        await saver.adelete_thread(thread)


async def test_workflow_survives_a_restart():
    """Pause, drop every connection and object, then resume from PostgreSQL alone."""
    thread = f"it-{uuid.uuid4().hex[:8]}"
    async with AsyncPostgresSaver.from_conn_string(CHECKPOINT_URL) as saver1:
        await saver1.setup()
        async with MCPToolClient() as client1:
            g1 = build_graph(client1, RuleBasedReasoner()).compile(checkpointer=saver1, interrupt_after=["retrieve"])
            paused = await g1.ainvoke(initial_state("Why are Chennai shipments delayed?"), cfg(thread))
            assert "proposal" not in paused

    # everything above is closed: new connection, new MCP server process, new graph
    async with AsyncPostgresSaver.from_conn_string(CHECKPOINT_URL) as saver2:
        async with MCPToolClient() as client2:
            g2 = build_graph(client2, RuleBasedReasoner()).compile(checkpointer=saver2)
            state = await g2.aget_state(cfg(thread))
            assert state.next == ("diagnose",)
            assert state.values["evidence"]["delayed"]  # evidence came back from the database
            done = await g2.ainvoke(None, cfg(thread))
            assert done["proposal"]["root_cause"] == "mixed"
            assert client2.calls >= 1 and "get_delayed_shipments" not in str(done["trace"][-1])
        await saver2.adelete_thread(thread)
