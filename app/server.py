"""MCP server: read-only DB tools, an external weather tool, schema/runbook resources, prompts.

Run locally (stdio transport):  python server.py
"""
import json
from pathlib import Path

from mcp.server.fastmcp import FastMCP

import tools
import weather
import writer
from db import run_query

mcp = FastMCP("supply-chain-triage", log_level="WARNING")

RUNBOOK_DIR = Path(__file__).parent / "runbooks"


# ---------------------------------------------------------------- Tools (read-only)
@mcp.tool()
def get_delayed_shipments(
    carrier: str | None = None, origin_city: str | None = None, limit: int = 20
) -> list[dict]:
    """List delayed shipments, most overdue first. Optional filters: carrier name, origin city."""
    return tools.get_delayed_shipments(carrier, origin_city, limit)


@mcp.tool()
def get_low_stock(city: str | None = None, limit: int = 20) -> list[dict]:
    """List inventory rows below their reorder threshold, biggest shortfall first."""
    return tools.get_low_stock(city, limit)


@mcp.tool()
def get_carrier_performance() -> list[dict]:
    """Per-carrier delay rate right now compared with its advertised on-time rate."""
    return tools.get_carrier_performance()


@mcp.tool()
def get_shipment_detail(shipment_id: int) -> dict | None:
    """Full detail and line items for one shipment. Returns null if it does not exist."""
    return tools.get_shipment_detail(shipment_id)


@mcp.tool()
async def get_weather_forecast(city: str) -> dict:
    """3-day rain and wind forecast for an allowed city, with a disruption-risk flag per day."""
    return await weather.get_weather_forecast(city)


# ---------------------------------------------------------------- Tool (guarded write)
@mcp.tool()
def execute_approved_action(action_id: int) -> dict:
    """Apply ONE action that a human has already approved. Refuses anything else.

    Takes only an id: what to change comes from the approved record, never from the caller.
    """
    if not isinstance(action_id, int) or action_id < 1:
        raise ValueError("action_id must be a positive integer")
    try:
        return writer.execute_action(action_id)
    except writer.ExecutionRefused as exc:
        raise ValueError(str(exc)) from exc


# ---------------------------------------------------------------- Resources
@mcp.resource("schema://tables")
def schema_tables() -> str:
    """Every table and column in the database, so the agent never guesses names."""
    rows = run_query(
        """
        SELECT table_name, column_name, data_type, is_nullable
        FROM information_schema.columns
        WHERE table_schema = 'public'
        ORDER BY table_name, ordinal_position
        """
    )
    grouped: dict[str, list[dict]] = {}
    for r in rows:
        grouped.setdefault(r["table_name"], []).append(
            {"column": r["column_name"], "type": r["data_type"], "nullable": r["is_nullable"]}
        )
    return json.dumps(grouped, indent=2)


@mcp.resource("runbook://triage")
def triage_runbook() -> str:
    """Operational triage guidelines: severity levels, diagnosis order, allowed actions."""
    return (RUNBOOK_DIR / "triage.md").read_text(encoding="utf-8")


# ---------------------------------------------------------------- Prompts
@mcp.prompt()
def triage_prompt(focus: str = "all warehouses") -> str:
    """Start a bottleneck triage for a warehouse, city or carrier."""
    return (
        f"You are a supply-chain triage analyst. Investigate bottlenecks for: {focus}.\n"
        "Read the schema://tables and runbook://triage resources first. Then use the tools: "
        "delayed shipments, carrier performance, low stock, weather. "
        "List what you found, ranked by severity per the runbook."
    )


@mcp.prompt()
def diagnostic_prompt(shipment_id: int) -> str:
    """Find the root cause of one delayed shipment."""
    return (
        f"Diagnose why shipment {shipment_id} is delayed. Fetch its detail, the carrier's "
        "performance, stock levels at the origin warehouse and the weather at the origin and "
        "destination cities. State the root cause (carrier, weather, inventory or mixed) and "
        "cite the evidence. Do not propose any change yet."
    )


@mcp.prompt()
def executive_report_prompt() -> str:
    """Write a short executive summary of the current situation."""
    return (
        "Write a 5-line executive summary for a non-technical manager: how many shipments are "
        "delayed, the main cause, which products are at risk of stock-out, and the one action "
        "you recommend. Use only data returned by the tools."
    )


if __name__ == "__main__":
    mcp.run()
