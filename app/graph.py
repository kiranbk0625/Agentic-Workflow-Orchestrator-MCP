"""LangGraph workflow:  intake -> retrieve -> diagnose -(loop while evidence is missing)-> draft.

* intake    classify the request, ground it in real carrier/city names, load the runbook
* retrieve  call MCP tools (SQL + weather). Round 1 is broad; later rounds fetch only what
            the diagnosis asked for
* diagnose  find the root cause; if more evidence would help, ask for it (this is the cycle)
* draft     build a structured action proposal (JSON + Markdown). Nothing is executed.
"""
import asyncio
import operator
from typing import Annotated, Any, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

import analysis
import security
from config import MAX_ITERATIONS
from llm import Reasoner
from mcp_client import ToolCallError
from weather import CITY_COORDS


def merge_evidence(old: dict | None, new: dict | None) -> dict:
    """Reducer: merge evidence from successive retrieve rounds instead of overwriting it."""
    merged = dict(old or {})
    for key, value in (new or {}).items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = {**merged[key], **value}
        else:
            merged[key] = value
    return merged


class TriageState(TypedDict, total=False):
    request: str
    category: str
    focus: dict
    runbook: str
    evidence: Annotated[dict, merge_evidence]
    attempted: Annotated[list, operator.add]
    iteration: int
    diagnosis: dict
    proposal: dict
    report_md: str
    trace: Annotated[list, operator.add]
    security: Annotated[list, operator.add]
    action_ids: dict
    decisions: dict
    decided_by: str
    execution: list


def initial_state(request: str) -> dict:
    """Screen the request first. Raises ValueError / security.RequestRejected before anything runs."""
    request = security.screen_request(request)
    return {"request": request, "iteration": 0, "attempted": [], "evidence": {}, "trace": [], "security": []}


def build_graph(client, reasoner: Reasoner, approvals=None) -> StateGraph:
    """`approvals` enables the human approval gate. Without it the workflow stops after drafting
    its proposal, so nothing can ever be executed."""

    async def intake(state: TriageState) -> dict:
        carriers = await client.call("get_carrier_performance")
        runbook = await client.read_resource("runbook://triage")
        cls = await reasoner.classify(state["request"], sorted(CITY_COORDS), [c["carrier"] for c in carriers])
        known_carriers = {c["carrier"] for c in carriers}
        focus = {
            "city": cls.city if cls.city in CITY_COORDS else None,
            "carrier": cls.carrier if cls.carrier in known_carriers else None,
            "shipment_id": cls.shipment_id,
        }
        return {
            "category": cls.category,
            "focus": focus,
            "runbook": runbook,
            "evidence": {"carriers": carriers},
            "trace": [f"intake: category={cls.category} focus={ {k: v for k, v in focus.items() if v} }"],
        }

    async def retrieve(state: TriageState) -> dict:
        focus = state.get("focus", {})
        have_attempted = set(state.get("attempted", []))
        iteration = state.get("iteration", 0)
        new_ev: dict[str, Any] = {"details": {}, "weather": {}, "errors": {}}
        new_attempted: list[str] = []
        delayed_rows: list[dict] = []

        async def fetch(sig: str) -> None:
            nonlocal delayed_rows
            if sig in have_attempted or sig in new_attempted:
                return
            new_attempted.append(sig)
            kind, _, arg = sig.partition(":")
            try:
                if sig == "delayed_shipments":
                    args = {"limit": 20}
                    if focus.get("carrier"):
                        args["carrier"] = focus["carrier"]
                    if focus.get("city"):
                        args["origin_city"] = focus["city"]
                    delayed_rows = await client.call("get_delayed_shipments", args)
                    new_ev["delayed"] = delayed_rows
                elif sig == "low_stock":
                    args = {"limit": 20}
                    if focus.get("city"):
                        args["city"] = focus["city"]
                    new_ev["low_stock"] = await client.call("get_low_stock", args)
                elif kind == "detail":
                    new_ev["details"][arg] = await client.call("get_shipment_detail", {"shipment_id": int(arg)})
                elif kind == "weather":
                    new_ev["weather"][arg] = await client.call("get_weather_forecast", {"city": arg})
            except ToolCallError as exc:
                new_ev["errors"][sig] = str(exc)

        if iteration == 0:
            await fetch("delayed_shipments")
            await fetch("low_stock")
            ids = ([focus["shipment_id"]] if focus.get("shipment_id") else []) + [
                r["shipment_id"] for r in delayed_rows[: analysis.MAX_DETAILS]
            ]
            for sid in dict.fromkeys(ids):
                await fetch(f"detail:{sid}")
        else:
            for sig in state.get("diagnosis", {}).get("missing", []):
                if analysis.is_valid_signature(sig):
                    await fetch(sig)

        new_ev = {k: v for k, v in new_ev.items() if v not in ({}, None)}
        new_ev, notes = security.sanitize_value(new_ev)  # planted instructions in DB text never reach a reasoner
        return {
            "evidence": new_ev,
            "attempted": new_attempted,
            "iteration": iteration + 1,
            "security": notes,
            "trace": [f"retrieve[round {iteration + 1}]: {', '.join(new_attempted) or 'nothing new'}"],
        }

    async def diagnose(state: TriageState) -> dict:
        attempted = set(state.get("attempted", []))
        view = {
            "request": state["request"],
            "category": state.get("category"),
            "focus": state.get("focus", {}),
            "runbook": state.get("runbook", ""),
            "evidence": state.get("evidence", {}),
            "attempted": sorted(attempted),
            "iteration": state.get("iteration", 0),
        }
        d = await reasoner.diagnose(view)
        # Only allowlisted, not-yet-tried evidence requests may keep the loop alive.
        missing = [m for m in dict.fromkeys(d.missing) if analysis.is_valid_signature(m) and m not in attempted]
        diagnosis = {**d.model_dump(), "missing": missing[: analysis.MAX_MISSING], "by": reasoner.name}
        note = f"diagnose: root_cause={d.root_cause} confidence={d.confidence}"
        if diagnosis["missing"]:
            note += f" -> needs {diagnosis['missing']}"
        return {"diagnosis": diagnosis, "trace": [note]}

    def route_after_diagnose(state: TriageState) -> str:
        if state["diagnosis"]["missing"] and state.get("iteration", 0) < MAX_ITERATIONS:
            return "retrieve"
        return "draft"

    async def draft(state: TriageState) -> dict:
        ev = state.get("evidence", {})
        result = analysis.analyze(ev, state.get("attempted", []))
        diag = state["diagnosis"]
        actions = analysis.propose_actions(ev, result)
        limitations = []
        if ev.get("errors"):
            limitations += [f"Tool problem ({sig}): {msg}" for sig, msg in ev["errors"].items()]
        for city in result["signals"].get("weather", {}).get("forecast_unavailable", []):
            limitations.append(f"Live forecast for {city} was unavailable.")
        limitations += [f"Security: {n}" for n in dict.fromkeys(state.get("security", []))]
        if len(ev.get("delayed") or []) > analysis.MAX_DETAILS:
            limitations.append(f"Line items were checked for the {analysis.MAX_DETAILS} most overdue shipments only.")
        notes = []
        if diag["root_cause"] != result["root_cause"]:
            notes.append(f"Diagnosis ({diag['by']}) said '{diag['root_cause']}' but the rule check found "
                         f"'{result['root_cause']}'. Actions follow the rule check.")
        n_delayed = len(ev.get("delayed") or [])
        n_mut = sum(a["requires_approval"] for a in actions)
        proposal = {
            "request": state["request"],
            "category": state.get("category"),
            "summary": f"{n_delayed} delayed shipment(s); root cause: {diag['root_cause']} "
                       f"({diag['confidence']} confidence); {n_mut} change(s) need human approval.",
            "root_cause": diag["root_cause"],
            "confidence": diag["confidence"],
            "severity": diag.get("severity", result["severity"]),
            "findings": diag["findings"],
            "actions": actions,
            "limitations": limitations,
            "notes": notes,
            "rounds": state.get("iteration", 0),
            "diagnosed_by": diag["by"],
        }
        return {
            "proposal": proposal,
            "report_md": render_markdown(proposal),
            "trace": [f"draft: {len(actions)} action(s), {n_mut} requiring approval"],
        }

    def mutating(state: TriageState) -> list[dict]:
        return [a for a in state["proposal"]["actions"] if a["requires_approval"]]

    def route_after_draft(state: TriageState) -> str:
        return "register" if approvals is not None and mutating(state) else END

    async def register(state: TriageState, config: RunnableConfig) -> dict:
        thread_id = config["configurable"]["thread_id"]
        ids = await asyncio.to_thread(approvals.register, state["proposal"]["actions"], thread_id)
        return {"action_ids": ids, "trace": [f"register: {len(ids)} action(s) stored as 'proposed'"]}

    async def review(state: TriageState) -> dict:
        ids = state["action_ids"]
        pending = [
            {"id": a["id"], "type": a["type"], "target": a["target"], "params": a["params"],
             "rationale": a["rationale"], "log_id": ids[a["id"]]}
            for a in mutating(state)
        ]
        # The workflow stops here and waits for a human. Nothing below runs until they answer.
        answer = interrupt({"type": "approval_required", "actions": pending})
        answer = answer if isinstance(answer, dict) else {}
        decisions = answer.get("decisions") if isinstance(answer.get("decisions"), dict) else {}
        return {"decisions": decisions, "decided_by": str(answer.get("decided_by") or ""),
                "trace": [f"review: human answered for {sorted(decisions) or 'nothing'}"]}

    async def execute(state: TriageState) -> dict:
        by, results = state.get("decided_by", ""), []
        for a in mutating(state):
            log_id = state["action_ids"][a["id"]]
            # Fail closed: only the exact word "approve" counts. Anything else is a rejection.
            approved = state.get("decisions", {}).get(a["id"]) == "approve"
            current = await asyncio.to_thread(approvals.status, log_id)
            if current and current["executed_at"]:
                results.append({"id": a["id"], "outcome": "executed", "detail": current["result"]})
                continue
            try:
                await asyncio.to_thread(approvals.decide, log_id, "approved" if approved else "rejected", by)
            except ValueError as exc:  # e.g. no named human recorded: treat as not approved
                results.append({"id": a["id"], "outcome": "not_executed", "detail": str(exc)})
                continue
            if not approved:
                results.append({"id": a["id"], "outcome": "rejected", "detail": f"rejected by {by}"})
                continue
            try:
                res = await client.call("execute_approved_action", {"action_id": log_id}, write=True)
                results.append({"id": a["id"], "outcome": "executed", "detail": res["result"]})
            except ToolCallError as exc:
                results.append({"id": a["id"], "outcome": "failed", "detail": str(exc)[:200]})
        n_ok = sum(r["outcome"] == "executed" for r in results)
        return {"execution": results, "trace": [f"execute: {n_ok} executed, {len(results) - n_ok} not executed"]}

    async def finalize(state: TriageState) -> dict:
        proposal = {**state["proposal"], "execution": state.get("execution", []), "decided_by": state.get("decided_by", "")}
        for a in proposal["actions"]:
            for r in proposal["execution"]:
                if r["id"] == a["id"]:
                    a["status"] = r["outcome"]
        return {"proposal": proposal, "report_md": render_markdown(proposal), "trace": ["finalize: report updated"]}

    g = StateGraph(TriageState)
    g.add_node("register", register)
    g.add_node("review", review)
    g.add_node("execute", execute)
    g.add_node("finalize", finalize)
    g.add_node("intake", intake)
    g.add_node("retrieve", retrieve)
    g.add_node("diagnose", diagnose)
    g.add_node("draft", draft)
    g.add_edge(START, "intake")
    g.add_edge("intake", "retrieve")
    g.add_edge("retrieve", "diagnose")
    g.add_conditional_edges("diagnose", route_after_diagnose, {"retrieve": "retrieve", "draft": "draft"})
    g.add_conditional_edges("draft", route_after_draft, {"register": "register", END: END})
    g.add_edge("register", "review")
    g.add_edge("review", "execute")
    g.add_edge("execute", "finalize")
    g.add_edge("finalize", END)
    return g


def _footer(p: dict) -> str:
    if any(r["outcome"] == "executed" for r in p.get("execution", [])):
        return "Only the changes a human approved were applied."
    if p.get("execution"):
        return "No changes were applied."
    return "Nothing has been executed."


def render_markdown(p: dict) -> str:
    lines = [
        "# Triage report",
        "",
        f"**Request:** {p['request']}",
        f"**Severity:** {p['severity']}  |  **Root cause:** {p['root_cause']}  |  **Confidence:** {p['confidence']}",
        "",
        p["summary"],
        "",
        "## Findings",
        *[f"- {f}" for f in p["findings"]],
        "",
        "## Proposed actions",
    ]
    if not p["actions"]:
        lines.append("- None.")
    for a in p["actions"]:
        tag = "NEEDS APPROVAL (changes data)" if a["requires_approval"] else "advice only"
        lines.append(f"- **{a['id']} {a['type']}** on {a['target']} [{tag}]")
        lines.append(f"  - {a['rationale']}")
        if a["requires_approval"]:
            lines.append(f"  - params: {a['params']}")
    if p.get("execution"):
        lines += ["", f"## Decisions (by {p.get('decided_by') or 'unknown'})"]
        lines += [f"- {r['id']}: **{r['outcome']}** - {r['detail']}" for r in p["execution"]]
    if p["limitations"] or p["notes"]:
        lines += ["", "## Limitations"]
        lines += [f"- {x}" for x in p["limitations"] + p["notes"]]
    lines += ["", f"_Workflow rounds: {p['rounds']}. Diagnosed by: {p['diagnosed_by']}. {_footer(p)}_"]
    return "\n".join(lines)
