"""Tests for the deterministic analysis and the rule-based reasoner. No DB, no network."""
import copy

import pytest

import analysis
from conftest import RAIN_FORECAST, SNAPSHOT
from llm import RuleBasedReasoner


def evidence(**overrides):
    ev = copy.deepcopy(SNAPSHOT)
    ev.update(overrides)
    return ev


# ------------------------------------------------------------------ analyze
def test_seed_data_is_mixed_with_all_three_signals():
    res = analysis.analyze(evidence(weather={"Chennai": RAIN_FORECAST}))
    assert res["root_cause"] == "mixed"
    assert set(res["signals"]) == {"carrier", "weather", "inventory"}
    assert res["signals"]["carrier"]["carrier"] == "SouthLine Freight"
    assert res["severity"] == "high"


def test_missing_weather_lowers_confidence_and_requests_it():
    res = analysis.analyze(evidence())
    assert res["confidence"] == "low"
    assert "weather:Chennai" in res["missing"]


def test_loop_ends_once_weather_was_attempted():
    res = analysis.analyze(evidence(), attempted={"weather:Chennai", "detail:1", "detail:2", "detail:3", "detail:9"})
    assert res["missing"] == []
    assert res["confidence"] != "low"


def test_confidence_high_with_forecast_and_all_details():
    res = analysis.analyze(evidence(weather={"Chennai": RAIN_FORECAST}))
    assert res["missing"] == []
    assert res["confidence"] == "high"


def test_unavailable_forecast_gives_medium_confidence():
    ev = evidence(weather={"Chennai": {"city": "Chennai", "available": False, "error": "x"}})
    res = analysis.analyze(ev, attempted={"weather:Chennai"})
    assert res["confidence"] == "medium"
    assert "weather" in res["signals"]  # logged reasons still count


def test_no_delays_and_no_low_stock_is_none():
    res = analysis.analyze({"carriers": SNAPSHOT["carriers"], "delayed": [], "low_stock": []})
    assert res["root_cause"] == "none" and res["missing"] == []


def test_low_stock_without_delays_is_inventory():
    res = analysis.analyze({"carriers": SNAPSHOT["carriers"], "delayed": [], "low_stock": SNAPSHOT["low_stock"]})
    assert res["root_cause"] == "inventory"
    assert res["severity"] == "high"  # cooking oil is at 90 of 400


def test_single_delay_with_no_pattern_is_unclear():
    row = {**SNAPSHOT["delayed"][0], "delay_reason": "driver sick", "carrier": "FastTrack Logistics"}
    ev = {"carriers": SNAPSHOT["carriers"], "delayed": [row], "low_stock": [], "details": {}}
    res = analysis.analyze(ev, attempted={f"detail:{row['shipment_id']}"})
    assert res["root_cause"] == "unclear"


def test_inventory_only_linked_when_item_is_in_a_delayed_shipment():
    ev = evidence(details={})  # no line items -> no link can be made
    res = analysis.analyze(ev)
    assert "inventory" not in res["signals"]
    assert any(m.startswith("detail:") for m in res["missing"])


# ------------------------------------------------------------------ allowlist
@pytest.mark.parametrize("sig", ["weather:Chennai", "weather:Kochi", "detail:7", "detail:123456"])
def test_valid_signatures(sig):
    assert analysis.is_valid_signature(sig)


@pytest.mark.parametrize(
    "sig",
    ["weather:Atlantis", "detail:-1", "detail:abc", "DROP TABLE shipments", "weather:", "sql:select 1", "detail:0", "", "detail:99999999999"],
)
def test_invalid_signatures_are_rejected(sig):
    assert not analysis.is_valid_signature(sig)


# ------------------------------------------------------------------ actions
def test_mutating_actions_always_require_approval_and_are_proposed_only():
    ev = evidence(weather={"Chennai": RAIN_FORECAST})
    actions = analysis.propose_actions(ev, analysis.analyze(ev))
    assert actions
    for a in actions:
        assert a["status"] == "proposed"
        if a["type"] == "raise_reorder_threshold":
            assert a["requires_approval"] is True
        else:
            assert a["requires_approval"] is False


def test_threshold_increase_is_capped():
    ev = evidence(weather={"Chennai": RAIN_FORECAST})
    for a in analysis.propose_actions(ev, analysis.analyze(ev)):
        if a["type"] == "raise_reorder_threshold":
            p = a["params"]
            assert p["current_threshold"] < p["new_threshold"] <= p["current_threshold"] * analysis.MAX_THRESHOLD_BUMP


def test_alternative_carrier_is_not_the_problem_carrier():
    ev = evidence(weather={"Chennai": RAIN_FORECAST})
    alt = [a for a in analysis.propose_actions(ev, analysis.analyze(ev)) if a["type"] == "consider_alternative_carrier"]
    assert alt and alt[0]["target"] != "SouthLine Freight"


def test_action_ids_are_unique_and_sequential():
    ev = evidence(weather={"Chennai": RAIN_FORECAST})
    ids = [a["id"] for a in analysis.propose_actions(ev, analysis.analyze(ev))]
    assert ids == [f"A{i}" for i in range(1, len(ids) + 1)]


# ------------------------------------------------------------------ classify
CITIES = ["Bengaluru", "Chennai", "Hyderabad"]
CARRIERS = ["FastTrack Logistics", "SouthLine Freight", "RoadRunner Cargo"]


@pytest.mark.parametrize(
    "text,category,city,carrier,sid",
    [
        ("Why are Chennai shipments delayed?", "delay", "Chennai", None, None),
        ("What is wrong with shipment #3?", "shipment", None, None, 3),
        ("Which items are about to run out of stock in Hyderabad", "stock", "Hyderabad", None, None),
        ("How is SouthLine doing lately", "carrier", None, "SouthLine Freight", None),
        ("Give me an overview", "general", None, None, None),
        ("fasttrack deliveries are late", "delay", None, "FastTrack Logistics", None),
    ],
)
async def test_rule_classifier(text, category, city, carrier, sid):
    c = await RuleBasedReasoner().classify(text, CITIES, CARRIERS)
    assert (c.category, c.city, c.carrier, c.shipment_id) == (category, city, carrier, sid)
