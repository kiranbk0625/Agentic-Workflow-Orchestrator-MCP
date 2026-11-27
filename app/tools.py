"""Read-only database tools. Each tool validates its input with Pydantic first."""
from pydantic import BaseModel, ConfigDict, Field

from db import run_query


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class DelayedShipmentsInput(_Strict):
    carrier: str | None = Field(default=None, min_length=1, max_length=50)
    origin_city: str | None = Field(default=None, min_length=1, max_length=50)
    limit: int = Field(default=20, ge=1, le=50)


class LowStockInput(_Strict):
    city: str | None = Field(default=None, min_length=1, max_length=50)
    limit: int = Field(default=20, ge=1, le=50)


class ShipmentDetailInput(_Strict):
    shipment_id: int = Field(ge=1)


def get_delayed_shipments(
    carrier: str | None = None, origin_city: str | None = None, limit: int = 20
) -> list[dict]:
    """Delayed shipments, most overdue first. Optional filters: carrier name, origin city."""
    args = DelayedShipmentsInput(carrier=carrier, origin_city=origin_city, limit=limit)
    sql = """
        SELECT s.shipment_id,
               w.name  AS origin_warehouse,
               w.city  AS origin_city,
               c.name  AS carrier,
               s.destination_city,
               s.promised_at,
               s.delay_reason,
               ROUND(EXTRACT(EPOCH FROM (now() - s.promised_at)) / 86400.0, 1) AS days_overdue
        FROM shipments s
        JOIN warehouses w ON w.warehouse_id = s.origin_warehouse_id
        JOIN carriers   c ON c.carrier_id   = s.carrier_id
        WHERE s.status = 'delayed'
          AND (%(carrier)s::text IS NULL OR lower(c.name) = lower(%(carrier)s::text))
          AND (%(city)s::text    IS NULL OR lower(w.city) = lower(%(city)s::text))
        ORDER BY days_overdue DESC
        LIMIT %(limit)s
    """
    return run_query(
        sql, {"carrier": args.carrier, "city": args.origin_city, "limit": args.limit}
    )


def get_low_stock(city: str | None = None, limit: int = 20) -> list[dict]:
    """Inventory rows below their reorder threshold, biggest shortfall first."""
    args = LowStockInput(city=city, limit=limit)
    sql = """
        SELECT w.name AS warehouse,
               w.city,
               p.sku,
               p.name AS product,
               i.quantity,
               i.reorder_threshold,
               i.reorder_threshold - i.quantity AS shortfall
        FROM inventory i
        JOIN warehouses w ON w.warehouse_id = i.warehouse_id
        JOIN products   p ON p.product_id   = i.product_id
        WHERE i.quantity < i.reorder_threshold
          AND (%(city)s::text IS NULL OR lower(w.city) = lower(%(city)s::text))
        ORDER BY shortfall DESC
        LIMIT %(limit)s
    """
    return run_query(sql, {"city": args.city, "limit": args.limit})


def get_carrier_performance() -> list[dict]:
    """Per-carrier shipment counts and live delay rate vs advertised on-time rate."""
    sql = """
        SELECT c.name AS carrier,
               c.on_time_rate AS advertised_on_time_rate,
               count(s.shipment_id) AS total_shipments,
               count(*) FILTER (WHERE s.status = 'delayed') AS delayed_shipments,
               ROUND(
                   count(*) FILTER (WHERE s.status = 'delayed')::numeric
                   / NULLIF(count(s.shipment_id), 0), 2
               ) AS current_delay_rate
        FROM carriers c
        LEFT JOIN shipments s ON s.carrier_id = c.carrier_id
        GROUP BY c.carrier_id, c.name, c.on_time_rate
        ORDER BY current_delay_rate DESC NULLS LAST
        LIMIT 50
    """
    return run_query(sql)


def get_shipment_detail(shipment_id: int) -> dict | None:
    """One shipment with its line items, or None if it does not exist."""
    args = ShipmentDetailInput(shipment_id=shipment_id)
    head = run_query(
        """
        SELECT s.shipment_id, s.status, s.destination_city, s.shipped_at, s.promised_at,
               s.delivered_at, s.delay_reason,
               w.name AS origin_warehouse, w.city AS origin_city, c.name AS carrier
        FROM shipments s
        JOIN warehouses w ON w.warehouse_id = s.origin_warehouse_id
        JOIN carriers   c ON c.carrier_id   = s.carrier_id
        WHERE s.shipment_id = %(id)s
        """,
        {"id": args.shipment_id},
    )
    if not head:
        return None
    items = run_query(
        """
        SELECT p.sku, p.name AS product, si.quantity
        FROM shipment_items si
        JOIN products p ON p.product_id = si.product_id
        WHERE si.shipment_id = %(id)s
        ORDER BY p.sku
        """,
        {"id": args.shipment_id},
    )
    return {**head[0], "items": items}
