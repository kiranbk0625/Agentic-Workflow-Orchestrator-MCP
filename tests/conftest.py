"""Shared test helpers: a stub MCP client that replays a snapshot of the seeded database."""
import asyncio
import json
import sys
from pathlib import Path

import pytest

# psycopg's async mode (used for the PostgreSQL checkpoints) cannot run on Windows' default
# event loop. Same switch as in app/run_triage.py; must happen before any test loop is made.
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

SNAPSHOT = json.loads((Path(__file__).parent / "fixtures" / "seed_snapshot.json").read_text())

RAIN_FORECAST = {
    "city": "Chennai",
    "available": True,
    "forecast": [
        {"date": "2026-11-28", "rain_mm": 48.0, "rain_probability_pct": 95, "max_wind_kmh": 32.0, "disruption_risk": "high"},
        {"date": "2026-11-29", "rain_mm": 12.0, "rain_probability_pct": 60, "max_wind_kmh": 20.0, "disruption_risk": "medium"},
        {"date": "2026-11-30", "rain_mm": 0.0, "rain_probability_pct": 10, "max_wind_kmh": 9.0, "disruption_risk": "low"},
    ],
}


class StubClient:
    """Same interface as MCPToolClient, but no subprocess and no database."""

    def __init__(self, snapshot=None, weather=None, runbook="stub runbook"):
        self.s = snapshot or SNAPSHOT
        self.weather = {"Chennai": RAIN_FORECAST} if weather is None else weather
        self.runbook = runbook
        self.log: list[tuple[str, dict]] = []
        self.calls = 0

    async def read_resource(self, uri):
        return self.runbook

    async def call(self, name, args=None):
        from mcp_client import ToolCallError

        args = args or {}
        self.calls += 1
        self.log.append((name, args))
        if name == "get_carrier_performance":
            return self.s["carriers"]
        if name == "get_delayed_shipments":
            rows = self.s["delayed"]
            if args.get("carrier"):
                rows = [r for r in rows if r["carrier"].lower() == args["carrier"].lower()]
            if args.get("origin_city"):
                rows = [r for r in rows if r["origin_city"].lower() == args["origin_city"].lower()]
            return rows[: args.get("limit", 20)]
        if name == "get_low_stock":
            rows = self.s["low_stock"]
            if args.get("city"):
                rows = [r for r in rows if r["city"].lower() == args["city"].lower()]
            return rows
        if name == "get_shipment_detail":
            return self.s["details"].get(str(args["shipment_id"]))
        if name == "get_weather_forecast":
            res = self.weather.get(args["city"])
            if res == "error":
                raise ToolCallError("get_weather_forecast: boom")
            return res or {"city": args["city"], "available": False, "error": "no data"}
        raise ToolCallError(f"unknown tool {name}")


@pytest.fixture
def stub():
    return StubClient()
