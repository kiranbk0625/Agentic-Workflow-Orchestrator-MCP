"""Deterministic analysis of gathered evidence. No LLM and no I/O, so it is easy to test.

`analyze` turns raw tool output into signals (carrier / weather / inventory), a root cause,
a confidence level and a list of *missing* evidence that would send the workflow around
its loop again. `propose_actions` turns the signals into concrete action proposals.
"""
import math
import re
from collections import Counter

from weather import CITY_COORDS

WEATHER_WORDS = ("rain", "flood", "storm", "cyclone", "weather", "monsoon")
MAX_DETAILS = 5          # how many delayed shipments we fetch line items for
MAX_MISSING = 4          # max extra evidence requests per round
CARRIER_SHARE = 0.6      # a carrier owns >= 60% of delays ...
CARRIER_GAP = 0.15       # ... and its live delay rate beats its promise by >= 15 points
THRESHOLD_BUMP = 1.25    # proposed reorder-threshold increase (+25%)
MAX_THRESHOLD_BUMP = 1.5  # hard cap on any proposed increase (+50%)
RISK_RANK = {"low": 0, "medium": 1, "high": 2}


def is_valid_signature(sig: str) -> bool:
    """Only these evidence requests are allowed, whoever asks (rules or an LLM)."""
    m = re.fullmatch(r"(weather|detail):(.+)", str(sig))
    if not m:
        return False
    kind, arg = m.groups()
    if kind == "weather":
        return arg in CITY_COORDS
    return arg.isdigit() and 1 <= int(arg) <= 10**9


def _weather_reason(row: dict) -> bool:
    reason = (row.get("delay_reason") or "").lower()
    return any(w in reason for w in WEATHER_WORDS)


def analyze(ev: dict, attempted=()) -> dict:
    attempted = set(attempted)
    delayed = ev.get("delayed") or []
    low = ev.get("low_stock") or []
    carriers = {c["carrier"]: c for c in (ev.get("carriers") or [])}
    details = ev.get("details") or {}
    weather = ev.get("weather") or {}

    if not delayed:
        if low:
            critical = any(r["quantity"] * 2 < r["reorder_threshold"] for r in low)
            return {
                "root_cause": "inventory",
                "confidence": "high",
                "severity": "high" if critical else "medium",
                "findings": [f"{len(low)} product(s) are below their reorder threshold; no shipments are delayed."],
                "missing": [],
                "signals": {"inventory": {"linked": [], "low_rows": low}},
            }
        return {
            "root_cause": "none",
            "confidence": "high",
            "severity": "low",
            "findings": ["No delayed shipments or low-stock items match this request."],
            "missing": [],
            "signals": {},
        }

    signals: dict = {}
    findings: list[str] = []
    missing: list[str] = []

    # ---- carrier signal
    by_carrier = Counter(d["carrier"] for d in delayed)
    top, n = by_carrier.most_common(1)[0]
    share = n / len(delayed)
    perf = carriers.get(top) or {}
    rate, promised = perf.get("current_delay_rate"), perf.get("advertised_on_time_rate")
    if rate is not None and promised is not None:
        gap = rate - (1 - promised)
        if share >= CARRIER_SHARE and gap >= CARRIER_GAP:
            signals["carrier"] = {
                "carrier": top,
                "delayed_shipments": n,
                "share_of_delays": round(share, 2),
                "live_delay_rate": rate,
                "advertised_on_time_rate": promised,
            }
            findings.append(
                f"Carrier: {top} owns {n} of {len(delayed)} delays; its live delay rate is "
                f"{rate:.0%} against an advertised {promised:.0%} on-time rate."
            )

    # ---- weather signal
    weather_ships = [d for d in delayed if _weather_reason(d)]
    origin_cities = [d["origin_city"] for d in weather_ships]
    forecast, unavailable = {}, []
    for city, res in weather.items():
        if res and res.get("available"):
            forecast[city] = max((day["disruption_risk"] for day in res["forecast"]), key=RISK_RANK.get)
        else:
            unavailable.append(city)
    high_origin = [c for c, r in forecast.items() if r == "high" and any(d["origin_city"] == c for d in delayed)]
    logged_share = len(weather_ships) / len(delayed)
    if logged_share >= 0.25 or high_origin:
        signals["weather"] = {
            "shipment_ids": [d["shipment_id"] for d in weather_ships],
            "cities": sorted(set(origin_cities)),
            "logged_reason_share": round(logged_share, 2),
            "forecast_risk": forecast,
            "forecast_unavailable": sorted(unavailable),
        }
        line = f"Weather: {len(weather_ships)} of {len(delayed)} delays cite weather in their logged reason"
        if forecast:
            line += "; forecast risk " + ", ".join(f"{c}={r}" for c, r in sorted(forecast.items()))
        elif unavailable:
            line += "; live forecast was unavailable, so this rests on the logged reasons only"
        findings.append(line + ".")
    for city, _ in Counter(origin_cities).most_common(3):
        sig = f"weather:{city}"
        if city in CITY_COORDS and sig not in attempted and city not in weather:
            missing.append(sig)

    # ---- inventory signal (low stock on items inside delayed shipments, at their origin)
    low_index = {(r["warehouse"], r["sku"]): r for r in low}
    linked: dict[tuple, dict] = {}
    for d in delayed:
        det = details.get(str(d["shipment_id"]))
        if not det:
            continue
        for item in det.get("items", []):
            row = low_index.get((det["origin_warehouse"], item["sku"]))
            if row:
                entry = linked.setdefault((row["warehouse"], row["sku"]), {**row, "shipment_ids": []})
                entry["shipment_ids"].append(d["shipment_id"])
    if linked:
        rows = sorted(linked.values(), key=lambda r: -r["shortfall"])
        signals["inventory"] = {"linked": rows, "low_rows": low}
        findings.append(
            f"Inventory: {len(rows)} item(s) in delayed shipments are also below reorder threshold at their origin "
            f"({', '.join(r['sku'] + '@' + r['city'] for r in rows[:4])})."
        )

    for d in delayed[:MAX_DETAILS]:
        sig = f"detail:{d['shipment_id']}"
        if str(d["shipment_id"]) not in details and sig not in attempted:
            missing.append(sig)
    missing = missing[:MAX_MISSING]

    # ---- verdict
    if not signals:
        root = "unclear"
    elif len(signals) == 1:
        root = next(iter(signals))
    else:
        root = "mixed"
    if missing:
        confidence = "low"
    elif root == "unclear" or len(delayed) > MAX_DETAILS or (
        "weather" in signals and signals["weather"]["forecast_unavailable"] and not signals["weather"]["forecast_risk"]
    ):
        confidence = "medium"
    else:
        confidence = "high"
    if not findings:
        findings.append("Delays found, but no carrier, weather or inventory pattern stands out.")

    max_over = max((d.get("days_overdue") or 0) for d in delayed)
    critical = any(r["quantity"] * 2 < r["reorder_threshold"] for r in signals.get("inventory", {}).get("linked", []))
    severity = "high" if (max_over >= 3 or critical) else "medium"

    return {
        "root_cause": root,
        "confidence": confidence,
        "severity": severity,
        "findings": findings,
        "missing": missing,
        "signals": signals,
    }


def propose_actions(ev: dict, result: dict) -> list[dict]:
    """Build action proposals from signals. Mutating actions always need human approval."""
    actions: list[dict] = []
    signals = result["signals"]

    def add(kind, target, params, rationale, mutating):
        actions.append(
            {
                "id": f"A{len(actions) + 1}",
                "type": kind,
                "target": target,
                "params": params,
                "rationale": rationale,
                "requires_approval": mutating,
                "status": "proposed",
            }
        )

    # 1) State-changing: raise reorder thresholds where delays lengthen lead time
    for row in signals.get("inventory", {}).get("linked", [])[:5]:
        cur = row["reorder_threshold"]
        new = min(math.ceil(cur * THRESHOLD_BUMP), math.floor(cur * MAX_THRESHOLD_BUMP))
        add(
            "raise_reorder_threshold",
            f"{row['warehouse']} / {row['sku']}",
            {"warehouse": row["warehouse"], "sku": row["sku"], "current_threshold": cur, "new_threshold": new},
            f"Stock is {row['quantity']} against a threshold of {cur} and the item is stuck in delayed shipment(s) "
            f"{row['shipment_ids']}; longer lead times justify a +25% buffer.",
            True,
        )

    # 2) Advice only (changes no data)
    if "carrier" in signals:
        c = signals["carrier"]
        add(
            "escalate_to_carrier",
            c["carrier"],
            {"delayed_shipments": c["delayed_shipments"]},
            f"{c['carrier']} is running {c['live_delay_rate']:.0%} late against a {c['advertised_on_time_rate']:.0%} promise.",
            False,
        )
        others = [x for x in (ev.get("carriers") or []) if x["carrier"] != c["carrier"]]
        if others:
            best = sorted(
                others,
                key=lambda x: (1.0 if x["current_delay_rate"] is None else x["current_delay_rate"], -(x["advertised_on_time_rate"] or 0)),
            )[0]
            add(
                "consider_alternative_carrier",
                best["carrier"],
                {"current_delay_rate": best["current_delay_rate"]},
                f"{best['carrier']} currently has the lowest delay rate ({best['current_delay_rate']:.0%}) "
                f"for new shipments from the affected warehouses.",
                False,
            )
    if "weather" in signals and signals["weather"]["cities"]:
        add(
            "notify_customers",
            ", ".join(signals["weather"]["cities"]),
            {"shipment_ids": signals["weather"]["shipment_ids"]},
            "Weather-related delays: proactively tell affected customers and re-check the forecast daily.",
            False,
        )
    if not signals.get("inventory", {}).get("linked") and signals.get("inventory", {}).get("low_rows"):
        add(
            "reorder_stock",
            "low-stock items",
            {"items": [r["sku"] + "@" + r["city"] for r in signals["inventory"]["low_rows"][:5]]},
            "Items are below threshold with no delayed inbound shipment explaining it: place replenishment orders.",
            False,
        )
    return actions
