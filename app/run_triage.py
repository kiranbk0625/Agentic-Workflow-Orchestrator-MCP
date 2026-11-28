"""Command-line runner for the triage workflow (PostgreSQL checkpoints + human approval gate).

Examples (from the project root, database running):
  python app/run_triage.py "Why are Chennai shipments delayed?" --thread demo-1
      -> investigates, then PAUSES and lists the changes that need your approval
  python app/run_triage.py --review demo-1                  # answer each one interactively
  python app/run_triage.py --decide demo-1 "A1=approve,A2=reject" --by kiran
  python app/run_triage.py --history demo-1                 # every saved step
  python app/run_triage.py "..." --pause-after retrieve     # stop early; continue with --resume
  python app/run_triage.py --resume demo-1
  python app/run_triage.py "..." --json                     # JSON instead of Markdown
Anything you do not explicitly approve is rejected.
"""
import argparse
import asyncio
import getpass
import json
import sys
import time
import uuid

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.types import Command

from approvals import DbApprovals
from config import CHECKPOINT_URL
from graph import build_graph, initial_state
from llm import make_reasoner
from mcp_client import MCPToolClient
from security import RequestRejected

# psycopg's async mode cannot use the default Windows event loop. The MCP client falls back
# to a thread-based subprocess on this loop, so both work together.
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


def pending_approvals(state) -> list[dict]:
    return [i.value for t in state.tasks for i in t.interrupts]


def show_pending(thread: str, pending: list[dict]) -> None:
    print(f"\nPAUSED: {sum(len(p['actions']) for p in pending)} change(s) need your approval. Nothing has been changed yet.\n")
    for p in pending:
        for a in p["actions"]:
            print(f"  {a['id']}  {a['type']}  {a['target']}")
            print(f"      change: {a['params']}")
            print(f"      why:    {a['rationale']}")
    print(f"\nDecide with:  python app/run_triage.py --decide {thread} \"A1=approve,A2=reject\" --by <your name>")
    print(f"or:           python app/run_triage.py --review {thread}")


def parse_decisions(text: str) -> dict:
    out = {}
    for part in text.split(","):
        if "=" in part:
            ref, verdict = part.split("=", 1)
            out[ref.strip()] = verdict.strip().lower()
    return out


def print_result(result: dict, args) -> None:
    print(json.dumps(result["proposal"], indent=2) if args.json else result["report_md"])
    if args.show_trace:
        print("\nTrace:")
        for line in result["trace"]:
            print("  ", line)


async def run(args) -> int:
    reasoner = make_reasoner(rules_only=args.rules_only)
    approvals = DbApprovals()
    async with AsyncPostgresSaver.from_conn_string(CHECKPOINT_URL) as saver:
        await saver.setup()
        async with MCPToolClient() as client:
            graph = build_graph(client, reasoner, approvals).compile(
                checkpointer=saver, interrupt_after=[args.pause_after] if args.pause_after else None
            )

            if args.history:
                config = {"configurable": {"thread_id": args.history}}
                snaps = [s async for s in graph.aget_state_history(config)]
                if not snaps:
                    print(f"No saved states for thread '{args.history}'.")
                    return 1
                for snap in reversed(snaps):
                    trace = snap.values.get("trace", [])
                    print(f"step {snap.metadata.get('step'):>2} | next={list(snap.next) or 'done'} | {trace[-1] if trace else '(start)'}")
                return 0

            thread = args.decide or args.review or args.resume or args.thread
            if args.decide or args.review:
                config = {"configurable": {"thread_id": thread}}
                state = await graph.aget_state(config)
                pending = pending_approvals(state)
                if not pending:
                    print(f"Thread '{thread}' is not waiting for approval.")
                    return 1
                who = (args.by or getpass.getuser()).strip()
                if args.decide:
                    decisions = parse_decisions(args.decide_text)
                else:
                    decisions = {}
                    for p in pending:
                        for a in p["actions"]:
                            print(f"{a['id']} {a['type']} on {a['target']}: {a['params']}")
                            decisions[a["id"]] = "approve" if input("  approve? [y/N] ").strip().lower() == "y" else "reject"
                print(f"Recording decisions as '{who}': {decisions}")
                result = await graph.ainvoke(Command(resume={"decisions": decisions, "decided_by": who}), config)
            elif args.resume:
                config = {"configurable": {"thread_id": thread}}
                state = await graph.aget_state(config)
                if not state.values:
                    print(f"No saved states for thread '{thread}'.")
                    return 1
                if pending_approvals(state):
                    show_pending(thread, pending_approvals(state))
                    return 0
                result = await graph.ainvoke(None, config) if state.next else state.values
            else:
                if not args.request:
                    print('Give a request, e.g.: python app/run_triage.py "Why are Chennai shipments delayed?"')
                    return 2
                thread = args.thread or time.strftime("triage-%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
                config = {"configurable": {"thread_id": thread}}
                if (await graph.aget_state(config)).values:
                    print(f"Thread '{thread}' already exists. Use --resume {thread} or pick a new --thread name.")
                    return 2
                try:
                    start = initial_state(args.request)
                except RequestRejected as exc:
                    print(f"REJECTED: {exc}\nNo tools were called and nothing was changed.")
                    return 3
                except ValueError as exc:
                    print(f"Invalid request: {exc}")
                    return 2
                result = await graph.ainvoke(start, config)

            print(f"[thread: {thread} | reasoner: {reasoner.name} | tool calls: {client.calls}]\n")
            state = await graph.aget_state(config)
            if pending_approvals(state):
                print(result["report_md"] if "report_md" in result else "")
                show_pending(thread, pending_approvals(state))
                return 0
            if "proposal" not in result:
                print("Paused before the proposal was drafted. Continue with:  --resume", thread)
                for line in result.get("trace", []):
                    print("  ", line)
                return 0
            print_result(result, args)
    return 0


def main() -> None:
    p = argparse.ArgumentParser(description="Supply-chain triage workflow")
    p.add_argument("request", nargs="?", help="what to investigate, in plain English")
    p.add_argument("--thread", help="name for this workflow run (default: auto)")
    p.add_argument("--history", metavar="THREAD", help="show saved step-by-step states of a run")
    p.add_argument("--resume", metavar="THREAD", help="continue a paused or interrupted run")
    p.add_argument("--decide", metavar="THREAD", help="answer a pending approval, e.g. --decide demo-1 \"A1=approve,A2=reject\"")
    p.add_argument("--review", metavar="THREAD", help="answer a pending approval interactively")
    p.add_argument("--by", help="your name, recorded in the audit log (default: your login name)")
    p.add_argument("--pause-after", choices=["intake", "retrieve", "diagnose"], help="stop after this node (demo of persistence)")
    p.add_argument("--rules-only", action="store_true", help="never call an LLM, even if a key is set")
    p.add_argument("--json", action="store_true", help="print the proposal as JSON")
    p.add_argument("--show-trace", action="store_true", help="print the node-by-node trace")
    args, extra = p.parse_known_args()
    if args.decide:  # the decisions string is the positional that follows --decide THREAD
        args.decide_text = args.request or (extra[0] if extra else "")
        args.request = None
    sys.exit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
