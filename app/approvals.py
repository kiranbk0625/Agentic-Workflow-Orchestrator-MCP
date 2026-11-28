"""Host-side bookkeeping for human approvals (uses the agent_approver role).

This module is imported by the workflow host, NOT by the MCP server, and is not exposed as a
tool. Only a human decision (arriving through the LangGraph interrupt) reaches decide().
"""
import json

import psycopg
from psycopg.rows import dict_row

from config import APPROVER_URL

_FORBIDDEN_DECIDERS = {"", "agent", "system", "assistant", "claude", "model", "llm"}


class DbApprovals:
    def __init__(self, url: str = APPROVER_URL):
        self.url = url

    def _conn(self):
        return psycopg.connect(self.url, row_factory=dict_row, options="-c statement_timeout=5000")

    def register(self, actions: list[dict], thread_id: str) -> dict[str, int]:
        """Store every state-changing proposal as status 'proposed'. Safe to call twice."""
        ids: dict[str, int] = {}
        with self._conn() as conn:
            for a in actions:
                if not a.get("requires_approval"):
                    continue
                conn.execute(
                    """INSERT INTO action_log (proposed_by, action_type, payload, status, thread_id, action_ref)
                       VALUES ('agent', %s, %s::jsonb, 'proposed', %s, %s)
                       ON CONFLICT (thread_id, action_ref) DO NOTHING""",
                    (a["type"], json.dumps(a["params"]), thread_id, a["id"]),
                )
                row = conn.execute(
                    "SELECT action_id FROM action_log WHERE thread_id = %s AND action_ref = %s", (thread_id, a["id"])
                ).fetchone()
                ids[a["id"]] = row["action_id"]
        return ids

    def decide(self, action_id: int, decision: str, decided_by: str) -> bool:
        """Record a human decision. Only a 'proposed' action can be decided, and only once."""
        if decision not in ("approved", "rejected"):
            raise ValueError("decision must be 'approved' or 'rejected'")
        if (decided_by or "").strip().lower() in _FORBIDDEN_DECIDERS:
            raise ValueError("A named human must be recorded as the decider.")
        with self._conn() as conn:
            cur = conn.execute(
                """UPDATE action_log SET status = %s, decided_by = %s, decided_at = now()
                    WHERE action_id = %s AND status = 'proposed'""",
                (decision, decided_by.strip(), action_id),
            )
            return cur.rowcount == 1

    def status(self, action_id: int) -> dict | None:
        with self._conn() as conn:
            return conn.execute(
                "SELECT action_id, status, decided_by, executed_at, result FROM action_log WHERE action_id = %s",
                (action_id,),
            ).fetchone()
