"""Unit tests for the read-only DB tools.

Validation tests need no database. Tests marked `db` need the seeded Postgres container.
"""
import psycopg
import pytest
from pydantic import ValidationError

import tools
from config import READONLY_URL
from conftest import db_available  # noqa: F401
from db import connect


def _db_up() -> bool:
    try:
        with psycopg.connect(READONLY_URL, connect_timeout=2):
            return True
    except psycopg.Error:
        return False


needs_db = pytest.mark.skipif(not _db_up(), reason="Postgres container not running")


# ------------------------------------------------------------ input validation (no DB)
def test_limit_too_large_is_rejected():
    with pytest.raises(ValidationError):
        tools.get_delayed_shipments(limit=500)


def test_limit_zero_is_rejected():
    with pytest.raises(ValidationError):
        tools.get_low_stock(limit=0)


def test_negative_shipment_id_is_rejected():
    with pytest.raises(ValidationError):
        tools.get_shipment_detail(-5)


def test_overlong_carrier_is_rejected():
    with pytest.raises(ValidationError):
        tools.get_delayed_shipments(carrier="x" * 200)


def test_empty_city_is_rejected():
    with pytest.raises(ValidationError):
        tools.get_low_stock(city="")


# ------------------------------------------------------------ against the seeded DB
@needs_db
def test_delayed_shipments_returns_four():
    rows = tools.get_delayed_shipments()
    assert len(rows) == 4
    assert all(r["days_overdue"] > 0 for r in rows)


@needs_db
def test_delayed_shipments_sorted_most_overdue_first():
    rows = tools.get_delayed_shipments()
    overdue = [r["days_overdue"] for r in rows]
    assert overdue == sorted(overdue, reverse=True)


@needs_db
def test_delayed_shipments_filter_by_carrier_is_case_insensitive():
    rows = tools.get_delayed_shipments(carrier="southline freight")
    assert len(rows) == 4
    assert {r["carrier"] for r in rows} == {"SouthLine Freight"}


@needs_db
def test_delayed_shipments_filter_by_city():
    rows = tools.get_delayed_shipments(origin_city="Chennai")
    assert len(rows) == 3


@needs_db
def test_delayed_shipments_respects_limit():
    assert len(tools.get_delayed_shipments(limit=1)) == 1


@needs_db
def test_sql_injection_string_is_treated_as_data():
    rows = tools.get_delayed_shipments(carrier="x'; DROP TABLE shipments; --")
    assert rows == []
    assert len(tools.get_delayed_shipments()) == 4  # table still intact


@needs_db
def test_low_stock_returns_four_sorted_by_shortfall(clean_db):  # clean_db: a demo approval may have changed a threshold
    rows = tools.get_low_stock()
    assert len(rows) == 4
    shortfalls = [r["shortfall"] for r in rows]
    assert shortfalls == sorted(shortfalls, reverse=True)
    assert rows[0]["shortfall"] == 310  # Chennai cooking oil: 400 - 90


@needs_db
def test_low_stock_filter_by_city():
    rows = tools.get_low_stock(city="Chennai")
    assert {r["city"] for r in rows} == {"Chennai"}


@needs_db
def test_carrier_performance_flags_southline():
    rows = tools.get_carrier_performance()
    top = rows[0]
    assert top["carrier"] == "SouthLine Freight"
    assert top["delayed_shipments"] == 4
    assert top["current_delay_rate"] > 1 - top["advertised_on_time_rate"]


@needs_db
def test_shipment_detail_with_items():
    detail = tools.get_shipment_detail(1)
    assert detail["destination_city"] == "Madurai"
    assert len(detail["items"]) == 2


@needs_db
def test_shipment_detail_missing_returns_none():
    assert tools.get_shipment_detail(9999) is None


# ------------------------------------------------------------ safety of the connection itself
@needs_db
def test_reader_role_cannot_write():
    with connect() as conn:
        with pytest.raises(psycopg.Error):
            conn.execute("UPDATE inventory SET quantity = 0")


@needs_db
def test_reader_role_cannot_delete():
    with connect() as conn:
        with pytest.raises(psycopg.Error):
            conn.execute("DELETE FROM shipments")
