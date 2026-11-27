# Agentic Workflow Orchestrator (MCP + LangGraph)

A stateful, human-in-the-loop agent that diagnoses supply-chain bottlenecks from a PostgreSQL
database and external APIs, proposes fixes, and **never changes data without human approval**.

**Domain:** Supply Chain Bottleneck Triage

## Architecture (Week 1)

```mermaid
flowchart LR
    U[User / Dashboard] --> G[LangGraph Orchestrator]
    G <--> C[MCP Client]
    C <--> S[MCP Server]
    S -->|read-only role: agent_reader| DB[(PostgreSQL)]
    S -->|guarded role: agent_writer| DB
    S --> API[External APIs: weather / carrier status]
    G -->|checkpoints| DB
    G -.->|interrupt before any write| H{Human Approve / Reject}
    H -.-> G
```

### Read vs write boundary
- `agent_reader`: SELECT only. Used by all diagnostic tools.
- `agent_writer`: can only update `inventory.reorder_threshold`, `shipments.status/delay_reason`,
  and write to `action_log`. Only reachable **after** human approval.

## Run it

```bash
docker compose up -d db
docker compose exec db psql -U admin -d supplychain -c "SELECT count(*) FROM shipments;"
```

## Verify the seeded problems exist

```sql
-- Low stock vs reorder threshold
SELECT w.name, p.sku, i.quantity, i.reorder_threshold
FROM inventory i JOIN warehouses w USING (warehouse_id) JOIN products p USING (product_id)
WHERE i.quantity < i.reorder_threshold;

-- Delayed shipments by carrier
SELECT c.name, count(*) FROM shipments s JOIN carriers c USING (carrier_id)
WHERE s.status = 'delayed' GROUP BY c.name;
```

## Roadmap
- [x] Week 1: Schema, seed data, Docker, architecture diagram
- [ ] Week 2: MCP server (tools, resources, prompts) + unit tests
- [ ] Week 3: LangGraph workflow with Postgres checkpointing
- [ ] Week 4: Human-in-the-loop gate, security, 15–20 test evaluation
- [ ] Week 5: Dashboard, AWS deploy, bilingual demo video
