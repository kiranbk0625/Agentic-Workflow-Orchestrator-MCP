"""Command-line runner for the triage workflow, with PostgreSQL-backed checkpoints.

Examples (from the project root, with the database running):
  python app/run_triage.py "Why are Chennai shipments delayed?"
  python app/run_triage.py "Why are Chennai shipments delayed?" --thread demo-1
  python app/run_triage.py --history demo-1          # step-by-step saved states
  python app/run_triage.py "Why is stock low?" --thread demo-2 --pause-after retrieve
  python app/run_triage.py --resume demo-2           # continue after a pause or a crash
  python app/run_triage.py "..." --json              # print the JSON proposal instead of Markdown
"""
import argparse
import asyncio
import json
import sys
import time
import uuid

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from config import CHECKPOINT_URL
from graph import build_graph, initial_state
from llm import make_reasoner
from mcp_client import MCPToolClient

# psycopg's async mode cannot use the default Windows event loop. The MCP client falls back
# to a thread-based subprocess on this loop, so both work together.
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


async def run(args) -> int:
    reasoner = make_reasoner(rules_only=args.rules_only)
    async with AsyncPostgresSaver.from_conn_string(CHECKPOINT_URL) as saver:
        await saver.setup()
        async with MCPToolClient() as client:
            graph = build_graph(client, reasoner).compile(
                checkpointer=saver, interrupt_after=[args.pause_after] if args.pause_after else None
            )

            if args.history:
                config = {"configurable": {"thread_id": args.history}}
                snaps = [s async for s in graph.aget_state_history(config)]
                if not snaps:
                    print(f"No saved states for thread '{args.history}'.")
                    return 1
                for snap in reversed(snaps):
                    step = snap.metadata.get("step")
                    trace = snap.values.get("trace", [])
                    last = trace[-1] if trace else "(start)"
                    print(f"step {step:>2} | next={list(snap.next) or 'done'} | {last}")
                return 0

            if args.resume:
                thread = args.resume
                config = {"configurable": {"thread_id": thread}}
                state = await graph.aget_state(config)
                if not state.values:
                    print(f"No saved states for thread '{thread}'.")
                    return 1
                if not state.next:
                    print("That workflow already finished.")
                    result = state.values
                else:
                    print(f"Resuming '{thread}' at: {list(state.next)}")
                    result = await graph.ainvoke(None, config)
            else:
                if not args.request:
                    print("Give a request, e.g.: python app/run_triage.py \"Why are Chennai shipments delayed?\"")
                    return 2
                thread = args.thread or time.strftime("triage-%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
                config = {"configurable": {"thread_id": thread}}
                existing = await graph.aget_state(config)
                if existing.values:
                    print(f"Thread '{thread}' already exists. Use --resume {thread} or pick a new --thread name.")
                    return 2
                result = await graph.ainvoke(initial_state(args.request), config)

            print(f"[thread: {thread} | reasoner: {reasoner.name} | tool calls: {client.calls}]\n")
            if "proposal" not in result:
                print("Paused before the proposal was drafted. Continue with:  --resume", thread)
                for line in result.get("trace", []):
                    print("  ", line)
                return 0
            print(json.dumps(result["proposal"], indent=2) if args.json else result["report_md"])
            if args.show_trace:
                print("\nTrace:")
                for line in result["trace"]:
                    print("  ", line)
    return 0


def main() -> None:
    p = argparse.ArgumentParser(description="Supply-chain triage workflow")
    p.add_argument("request", nargs="?", help="what to investigate, in plain English")
    p.add_argument("--thread", help="name for this workflow run (default: auto)")
    p.add_argument("--history", metavar="THREAD", help="show saved step-by-step states of a run")
    p.add_argument("--resume", metavar="THREAD", help="continue a paused or interrupted run")
    p.add_argument("--pause-after", choices=["intake", "retrieve", "diagnose"], help="stop after this node (demo of persistence)")
    p.add_argument("--rules-only", action="store_true", help="never call an LLM, even if a key is set")
    p.add_argument("--json", action="store_true", help="print the proposal as JSON")
    p.add_argument("--show-trace", action="store_true", help="print the node-by-node trace")
    sys.exit(asyncio.run(run(p.parse_args())))


if __name__ == "__main__":
    main()
