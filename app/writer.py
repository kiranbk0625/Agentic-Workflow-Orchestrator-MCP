"""The ONLY place that applies an approved change. Runs inside the MCP server process.

It takes just an action id. Everything else (what to change, by how much) comes from the
action_log row that a human approved, so the model can not alter parameters after approval.
A database trigger repeats these checks, so even a bug here can not slip a change through.
"""
import psycopg
from psycopg.rows import dict_row
from pydantic import BaseModel, ConfigDict, Field

from config import STATEMENT_TIMEOUT_MS, WRITER_URL

ALLOWED_ACTION_TYPES = {"raise_reorder_threshold"}
MAX_INCREASE = 1.5


class ExecutionRefused(Exception):
    """The action is not approved, already executed, stale or otherwise not allowed."""


class ThresholdChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    warehouse: str = Field(min_length=1, max_length=100)
    sku: str = Field(min_length=1, max_length=30)
    current_threshold: int = Field(ge=0)
    new_threshold: int = Field(ge=1)


def execute_action(action_id: int) -> dict:
    with psycopg.connect(
        WRITER_URL, row_factory=dict_row, options=f"-c statement_timeout={STATEMENT_TIMEOUT_MS}"
    ) as conn:
        with conn.transaction():
            row = conn.execute("SELECT * FROM action_log WHERE action_id = %s FOR UPDATE", (action_id,)).fetchone()
            if row is None:
                raise ExecutionRefused(f"Action {action_id} does not exist.")
            if row["status"] != "approved":
                raise ExecutionRefused(f"Action {action_id} is '{row['status']}', not approved.")
            if row["executed_at"] is not None:
                raise ExecutionRefused(f"Action {action_id} was already executed.")
            if not row["decided_by"] or row["decided_by"].lower() in {"agent", "system"}:
                raise ExecutionRefused(f"Action {action_id} has no human decision recorded.")
            if row["action_type"] not in ALLOWED_ACTION_TYPES:
                raise ExecutionRefused(f"Action type '{row['action_type']}' is not executable.")
            change = ThresholdChange.model_validate(row["payload"])
            if not change.current_threshold < change.new_threshold <= int(change.current_threshold * MAX_INCREASE):
                raise ExecutionRefused("Threshold change is outside the allowed range (+0% to +50%).")

            conn.execute("SELECT set_config('app.action_id', %s, true)", (str(action_id),))
            cur = conn.execute(
                """
                UPDATE inventory i SET reorder_threshold = %(new)s
                  FROM warehouses w, products p
                 WHERE i.warehouse_id = w.warehouse_id AND i.product_id = p.product_id
                   AND w.name = %(wh)s AND p.sku = %(sku)s
                   AND i.reorder_threshold = %(cur)s
                """,
                {"new": change.new_threshold, "wh": change.warehouse, "sku": change.sku, "cur": change.current_threshold},
            )
            if cur.rowcount != 1:
                raise ExecutionRefused("Stale action: the current threshold no longer matches what was approved.")
            message = (
                f"threshold for {change.warehouse}/{change.sku}: "
                f"{change.current_threshold} -> {change.new_threshold}"
            )
            conn.execute(
                "UPDATE action_log SET executed_at = now(), result = %s WHERE action_id = %s", (message, action_id)
            )
    return {"action_id": action_id, "executed": True, "result": message}
