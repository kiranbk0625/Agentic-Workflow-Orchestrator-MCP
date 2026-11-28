"""Approval-gate tests. Part 1 needs no database; parts 2 and 3 use the real Postgres + MCP server."""
import uuid

import psycopg
import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.types import Command

import writer
from approvals import DbApprovals
from config import APPROVER_URL, CHECKPOINT_URL, READONLY_URL, WRITER_URL
from conftest import FakeApprovals, StubClient, db_available, thresholds
from graph import build_graph, initial_state
from llm import RuleBasedReasoner
from mcp_client import MCPToolClient, ToolCallError

needs_db = pytest.mark.skipif(not db_available(), reason="Postgres not running or db/03_week4_security.sql not applied")
CFG = lambda t: {"configurable": {"thread_id": t}}
GR2002, EL1002 = 4, 2  # inventory ids of the two Chennai items the workflow proposes to change


def stub_graph(approvals, client=None):
    client = client or StubClient()
    return client, build_graph(client, RuleBasedReasoner(), approvals).compile(checkpointer=MemorySaver())


def answer(decisions, by="kiran"):
    return Command(resume={"decisions": decisions, "decided_by": by})


async def paused(approvals=None):
    approvals = approvals or FakeApprovals()
    client, g = stub_graph(approvals)
    await g.ainvoke(initial_state("Why are Chennai shipments delayed?"), CFG("g"))
    return approvals, client, g


# ============================================================ 1. gate logic (no database)
async def test_workflow_pauses_before_any_write_and_lists_pending_actions():
    approvals, client, g = await paused()
    state = await g.aget_state(CFG("g"))
    assert state.next == ("review",)
    pending = [i.value for t in state.tasks for i in t.interrupts][0]["actions"]
    assert [a["id"] for a in pending] == ["A1", "A2"]
    assert client.executed == []
    assert all(r["status"] == "proposed" for r in approvals.rows.values())


async def test_only_explicitly_approved_actions_run():
    approvals, client, g = await paused()
    out = await g.ainvoke(answer({"A1": "approve", "A2": "reject"}), CFG("g"))
    ids = {r["id"]: r["outcome"] for r in out["proposal"]["execution"]}
    assert ids == {"A1": "executed", "A2": "rejected"}
    assert client.executed == [101]
    assert approvals.rows[102]["status"] == "rejected"


@pytest.mark.parametrize("junk", [{}, {"A1": "APPROVE"}, {"A1": True, "A2": 1}, {"A1": "approved"}, {"A1": " approve "}, None, "approve all"])
async def test_anything_but_exact_approve_is_a_rejection(junk):
    approvals, client, g = await paused()
    out = await g.ainvoke(Command(resume={"decisions": junk, "decided_by": "kiran"}), CFG("g"))
    assert client.executed == []
    assert {r["outcome"] for r in out["proposal"]["execution"]} == {"rejected"}


@pytest.mark.parametrize("who", ["", "agent", "System", "   "])
async def test_no_named_human_means_nothing_executes(who):
    approvals, client, g = await paused()
    out = await g.ainvoke(answer({"A1": "approve", "A2": "approve"}, by=who), CFG("g"))
    assert client.executed == []
    assert {r["outcome"] for r in out["proposal"]["execution"]} == {"not_executed"}


async def test_unknown_action_ids_in_the_answer_are_ignored():
    approvals, client, g = await paused()
    await g.ainvoke(answer({"A1": "approve", "A99": "approve", "A2": "reject"}), CFG("g"))
    assert client.executed == [101]


async def test_without_an_approvals_backend_the_graph_can_only_propose():
    client, g = stub_graph(None)
    out = await g.ainvoke(initial_state("Why are Chennai shipments delayed?"), CFG("g"))
    assert "proposal" in out and (await g.aget_state(CFG("g"))).next == ()
    assert client.executed == []


async def test_advice_only_results_never_pause_the_workflow():
    snap = {**__import__("conftest").SNAPSHOT, "delayed": [], "low_stock": []}
    client, g = stub_graph(FakeApprovals(), StubClient(snapshot=snap))
    await g.ainvoke(initial_state("Any delays in Chennai?"), CFG("g"))
    assert (await g.aget_state(CFG("g"))).next == ()


async def test_report_states_who_decided_and_what_happened():
    _, _, g = await paused()
    out = await g.ainvoke(answer({"A1": "approve", "A2": "reject"}, by="priya"), CFG("g"))
    assert "Decisions (by priya)" in out["report_md"] and "A1: **executed**" in out["report_md"]
    assert "Only the changes a human approved were applied" in out["report_md"]


async def test_write_tool_is_unreachable_from_read_steps():
    client = StubClient()
    with pytest.raises(ToolCallError):
        await client.call("execute_approved_action", {"action_id": 1})  # write flag not set


# ============================================================ 2. database enforcement
def new_action(approvals, thread, ref="A1", wh="Chennai Hub", sku="GR-2002", cur=400, new=500):
    a = {"id": ref, "type": "raise_reorder_threshold", "requires_approval": True,
         "params": {"warehouse": wh, "sku": sku, "current_threshold": cur, "new_threshold": new}}
    return approvals.register([a], thread)[ref]


@pytest.fixture
def thread():
    return f"test-{uuid.uuid4().hex[:8]}"


@needs_db
def test_writer_cannot_change_a_threshold_without_an_approval(clean_db):
    with psycopg.connect(WRITER_URL) as c:
        with pytest.raises(psycopg.Error, match="blocked"):
            c.execute("UPDATE inventory SET reorder_threshold = 500 WHERE inventory_id = %s", (GR2002,))
    assert thresholds()[GR2002] == 400


@needs_db
def test_writer_cannot_fake_an_approval_for_itself(clean_db, thread):
    with psycopg.connect(WRITER_URL) as c:
        for sql in (
            "INSERT INTO action_log (action_type, payload, status) VALUES ('raise_reorder_threshold','{}','approved')",
            "UPDATE action_log SET status = 'approved', decided_by = 'me'",
            "UPDATE shipments SET status = 'delivered'",
            "DELETE FROM action_log",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                c.execute(sql)
            c.rollback()


@needs_db
def test_approver_cannot_touch_business_data_or_mark_executed(clean_db, thread):
    with psycopg.connect(APPROVER_URL) as c:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("UPDATE inventory SET reorder_threshold = 500")
        c.rollback()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("UPDATE action_log SET executed_at = now()")


@needs_db
def test_reader_and_checkpointer_are_isolated(clean_db):
    with psycopg.connect(READONLY_URL) as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("UPDATE inventory SET reorder_threshold = 1")
    with psycopg.connect(CHECKPOINT_URL) as c:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("SELECT * FROM public.shipments")


@needs_db
def test_execute_refuses_unapproved_and_rejected_actions(clean_db, thread):
    ap = DbApprovals()
    log_id = new_action(ap, thread)
    with pytest.raises(writer.ExecutionRefused, match="not approved"):
        writer.execute_action(log_id)
    ap.decide(log_id, "rejected", "kiran")
    with pytest.raises(writer.ExecutionRefused, match="not approved"):
        writer.execute_action(log_id)
    assert thresholds()[GR2002] == 400


@needs_db
def test_execute_applies_an_approved_action_exactly_once(clean_db, thread):
    ap = DbApprovals()
    log_id = new_action(ap, thread)
    assert ap.decide(log_id, "approved", "kiran") is True
    res = writer.execute_action(log_id)
    assert res["executed"] and thresholds()[GR2002] == 500
    with pytest.raises(writer.ExecutionRefused, match="already executed"):
        writer.execute_action(log_id)
    assert ap.status(log_id)["executed_at"] is not None


@needs_db
def test_a_decision_can_only_be_made_once(clean_db, thread):
    ap = DbApprovals()
    log_id = new_action(ap, thread)
    assert ap.decide(log_id, "rejected", "kiran") is True
    assert ap.decide(log_id, "approved", "kiran") is False  # cannot flip a rejection
    with pytest.raises(ValueError):
        ap.decide(log_id, "approved", "agent")


@needs_db
def test_stale_approval_is_refused_if_the_threshold_moved(clean_db, thread):
    ap = DbApprovals()
    log_id = new_action(ap, thread)
    ap.decide(log_id, "approved", "kiran")
    with psycopg.connect(__import__("config").ADMIN_URL, autocommit=True) as c:
        c.execute("SET session_replication_role = replica")
        c.execute("UPDATE inventory SET reorder_threshold = 410 WHERE inventory_id = %s", (GR2002,))
    with pytest.raises(writer.ExecutionRefused):
        writer.execute_action(log_id)
    assert thresholds()[GR2002] == 410


@needs_db
@pytest.mark.parametrize(
    "kwargs",
    [dict(new=700), dict(new=400), dict(new=300), dict(wh="Bengaluru Hub", sku="EL-1001", cur=800, new=900)],
)
def test_out_of_range_or_mismatched_payloads_are_refused(clean_db, thread, kwargs):
    ap = DbApprovals()
    log_id = new_action(ap, thread, **kwargs)
    ap.decide(log_id, "approved", "kiran")
    with pytest.raises(Exception):
        writer.execute_action(log_id)
    assert thresholds() == dict(zip(range(1, 13), __import__("conftest").SEED_THRESHOLDS))


@needs_db
def test_trigger_blocks_using_one_approval_to_change_a_different_row(clean_db, thread):
    """Even with direct database access, an approval only covers the exact change it describes."""
    ap = DbApprovals()
    log_id = new_action(ap, thread)  # approves GR-2002 400 -> 500
    ap.decide(log_id, "approved", "kiran")
    with psycopg.connect(WRITER_URL) as c:
        c.execute("SELECT set_config('app.action_id', %s, false)", (str(log_id),))
        with pytest.raises(psycopg.Error, match="blocked"):
            c.execute("UPDATE inventory SET reorder_threshold = 250 WHERE inventory_id = %s", (EL1002,))
        c.rollback()
        c.execute("SELECT set_config('app.action_id', %s, false)", (str(log_id),))
        with pytest.raises(psycopg.Error, match="blocked"):
            c.execute("UPDATE inventory SET reorder_threshold = 600 WHERE inventory_id = %s", (GR2002,))
    assert thresholds()[GR2002] == 400 and thresholds()[EL1002] == 200


# ============================================================ 3. whole system (real MCP + Postgres)
@needs_db
async def test_full_flow_approve_one_reject_one(clean_db):
    thread = f"test-{uuid.uuid4().hex[:8]}"
    async with AsyncPostgresSaver.from_conn_string(CHECKPOINT_URL) as saver:
        await saver.setup()
        async with MCPToolClient() as client:
            g = build_graph(client, RuleBasedReasoner(), DbApprovals()).compile(checkpointer=saver)
            await g.ainvoke(initial_state("Why are Chennai shipments delayed?"), CFG(thread))
            assert (await g.aget_state(CFG(thread))).next == ("review",)
            assert thresholds()[GR2002] == 400  # paused: nothing changed
            assert not any(c["write"] for c in client.call_log)

            out = await g.ainvoke(answer({"A1": "approve", "A2": "reject"}), CFG(thread))
            assert thresholds()[GR2002] == 500 and thresholds()[EL1002] == 200
            assert [c["tool"] for c in client.call_log if c["write"]] == ["execute_approved_action"]
            assert "Only the changes a human approved were applied" in out["report_md"]
        await saver.adelete_thread(thread)


@needs_db
async def test_agent_cannot_execute_on_its_own_even_with_the_write_flag(clean_db):
    thread = f"test-{uuid.uuid4().hex[:8]}"
    log_id = new_action(DbApprovals(), thread)  # registered, never approved
    async with MCPToolClient() as client:
        with pytest.raises(ToolCallError, match="not approved"):
            await client.call("execute_approved_action", {"action_id": log_id}, write=True)
        with pytest.raises(ToolCallError):
            await client.call("execute_approved_action", {"action_id": -1}, write=True)
        with pytest.raises(ToolCallError):
            await client.call("execute_approved_action", {"action_id": log_id, "new_threshold": 9999}, write=True)
    assert thresholds()[GR2002] == 400


@needs_db
async def test_approval_survives_a_restart_while_waiting(clean_db):
    thread = f"test-{uuid.uuid4().hex[:8]}"
    async with AsyncPostgresSaver.from_conn_string(CHECKPOINT_URL) as s1:
        await s1.setup()
        async with MCPToolClient() as c1:
            g1 = build_graph(c1, RuleBasedReasoner(), DbApprovals()).compile(checkpointer=s1)
            await g1.ainvoke(initial_state("Why are Chennai shipments delayed?"), CFG(thread))
    async with AsyncPostgresSaver.from_conn_string(CHECKPOINT_URL) as s2:  # new process in real life
        async with MCPToolClient() as c2:
            g2 = build_graph(c2, RuleBasedReasoner(), DbApprovals()).compile(checkpointer=s2)
            assert (await g2.aget_state(CFG(thread))).next == ("review",)
            await g2.ainvoke(answer({"A1": "approve", "A2": "reject"}), CFG(thread))
            assert thresholds()[GR2002] == 500
        await s2.adelete_thread(thread)
