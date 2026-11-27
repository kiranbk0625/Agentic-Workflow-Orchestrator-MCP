# Supply Chain Triage Runbook

## Severity guide
- **High**: a shipment is 3+ days overdue, or a stock-out is likely within 2 days.
- **Medium**: 1-3 days overdue, or stock is below the reorder threshold.
- **Low**: minor delay with a clear cause that is already clearing.

## Diagnosis order
1. Find the delayed shipments (`get_delayed_shipments`). Group by carrier and origin city.
2. Check carrier performance (`get_carrier_performance`). A carrier whose current delay rate is far above its advertised rate is a likely cause.
3. Check low stock (`get_low_stock`) for the same warehouses. Low stock plus delays means a stock-out risk.
4. Check the weather (`get_weather_forecast`) for origin and destination cities.
5. Decide the root cause: **carrier**, **weather**, **inventory**, or **mixed**. Cite the evidence for each.

## Allowed corrective actions (need human approval)
- Raise `reorder_threshold` for an inventory row.
- Update a shipment's `status` or `delay_reason`.

## Rules
- Never guess table or column names. Read the `schema://tables` resource first.
- Never propose an action without citing the data that justifies it.
- Every state change goes through the human approval step.
