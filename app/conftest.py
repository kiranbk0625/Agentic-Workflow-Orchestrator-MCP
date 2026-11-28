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
        self.executed: list[int] = []
        self.calls = 0

    async def read_resource(self, uri):
        return self.runbook

    async def call(self, name, args=None, *, write=False):
        from mcp_client import ToolCallError, check_allowed

        check_allowed(name, write)  # same allowlist the real client enforces
        args = args or {}
        self.calls += 1
        self.log.append((name, args))
        if name == "execute_approved_action":
            self.executed.append(args["action_id"])
            return {"action_id": args["action_id"], "executed": True, "result": f"stub applied {args['action_id']}"}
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


class FakeApprovals:
    """In-memory stand-in for DbApprovals, so gate logic can be tested without a database."""

    def __init__(self):
        self.rows: dict[int, dict] = {}
        self.next_id = 100

    def register(self, actions, thread_id):
        ids = {}
        for a in actions:
            if a.get("requires_approval"):
                self.next_id += 1
                ids[a["id"]] = self.next_id
                self.rows[self.next_id] = {"status": "proposed", "decided_by": None, "executed_at": None, "result": None}
        return ids

    def decide(self, action_id, decision, decided_by):
        if (decided_by or "").strip().lower() in {"", "agent", "system"}:
            raise ValueError("A named human must be recorded as the decider.")
        row = self.rows[action_id]
        if row["status"] != "proposed":
            return False
        row.update(status=decision, decided_by=decided_by)
        return True

    def status(self, action_id):
        return {"action_id": action_id, **self.rows[action_id]}


# ---------------------------------------------------------------- real-database helpers
from demo_data import SEED_THRESHOLDS, reset_demo_data, thresholds  # noqa: E402,F401


def db_available() -> bool:
    import psycopg
    from config import ADMIN_URL, APPROVER_URL, CHECKPOINT_URL, READONLY_URL, WRITER_URL

    try:
        for url in (READONLY_URL, WRITER_URL, APPROVER_URL, CHECKPOINT_URL, ADMIN_URL):
            with psycopg.connect(url, connect_timeout=2):
                pass
        with psycopg.connect(ADMIN_URL) as c:  # Week 4 migration applied?
            return c.execute("SELECT 1 FROM pg_trigger WHERE tgname = 'trg_enforce_approved_threshold'").fetchone() is not None
    except Exception:
        return False


@pytest.fixture
def clean_db():
    reset_demo_data()
    yield
    reset_demo_data()
